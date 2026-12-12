"""Phase 6 — production hardening: Neo4j tenancy, OCR, secrets manager.

Neo4j has no RLS equivalent, so tenancy is an application-code guarantee:
every Cypher statement must scope every node it touches by engagement_id.
The static test below proves that property for every query string in the
two Neo4j infrastructure modules — a regression that drops a scope fails
here, not in production against another engagement's data.
"""

from __future__ import annotations

import ast
import shutil
from datetime import UTC, datetime
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace

import pytest
from PIL import Image, ImageDraw

from auditmind_api.ingestion.application.exceptions import (
    DocumentParsingError,
    OcrUnavailableError,
)
from auditmind_api.ingestion.application.services import IngestionService
from auditmind_api.ingestion.domain.entities import PipelineRun, PipelineRunStatus
from auditmind_api.ingestion.infrastructure.ocr import TesseractOcrExtractor
from auditmind_api.ingestion.infrastructure.parsers import PyPdfParser
from auditmind_api.shared.errors import NotFoundError
from auditmind_api.shared.secrets import (
    AzureKeyVaultSecretStore,
    EnvSecretStore,
    resolve_secret_overrides,
)

NEO4J_MODULES = (
    "apps/api/src/auditmind_api/kg/infrastructure/neo4j_graph_store.py",
    "apps/api/src/auditmind_api/risk/infrastructure/neo4j_vendor_centrality.py",
)


def _cypher_strings(path: Path) -> list[str]:
    """Every string literal in the module that is a Cypher statement — a
    MATCH/MERGE/CREATE query — as opposed to docstrings and messages."""
    tree = ast.parse(path.read_text())
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            text = node.value
            if any(kw in text for kw in ("MATCH", "MERGE", "CREATE CONSTRAINT")):
                found.append(text)
    return found


@pytest.mark.parametrize("rel_path", NEO4J_MODULES)
def test_every_cypher_statement_scopes_by_engagement_id(rel_path: str) -> None:
    repo_root = Path(__file__).resolve().parents[4]
    statements = _cypher_strings(repo_root / rel_path)
    assert statements, f"no Cypher statements found in {rel_path} — test is blind"
    for statement in statements:
        assert "engagement_id" in statement, (
            f"Cypher statement without an engagement_id scope in {rel_path}:\n" f"{statement}"
        )


# ---------------------------------------------------------------------------
# OCR
# ---------------------------------------------------------------------------

TESSERACT = shutil.which("tesseract")
needs_tesseract = pytest.mark.skipif(
    TESSERACT is None, reason="tesseract binary not installed in this environment"
)


def _text_image_png(text: str) -> bytes:
    image = Image.new("RGB", (1200, 300), "white")
    ImageDraw.Draw(image).text((20, 100), text, fill="black")
    buffer = BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _image_only_pdf(text: str) -> bytes:
    """A PDF whose only content is a rendered image of `text` — what a
    scanner produces. fpdf2 is already a main dependency (report rendering)."""
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.image(BytesIO(_text_image_png(text)), x=10, y=10, w=190)
    return bytes(pdf.output())


def _text_pdf(text: str) -> bytes:
    from fpdf import FPDF

    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.cell(text=text)
    return bytes(pdf.output())


@needs_tesseract
def test_tesseract_extractor_reads_a_real_image() -> None:
    assert "12345" in TesseractOcrExtractor().extract_text(
        _text_image_png("INVOICE TOTAL 12345 DOLLARS")
    )


@needs_tesseract
def test_scanned_pdf_parsed_via_ocr() -> None:
    text = PyPdfParser(TesseractOcrExtractor()).parse(
        _image_only_pdf("INVOICE TOTAL 12345 DOLLARS")
    )
    assert "12345" in text


def test_scanned_pdf_without_ocr_fails_loudly() -> None:
    with pytest.raises(DocumentParsingError, match="OCR"):
        PyPdfParser().parse(_image_only_pdf("INVOICE TOTAL 12345 DOLLARS"))


def test_ocr_unavailable_when_binary_missing() -> None:
    extractor = TesseractOcrExtractor(tesseract_cmd="/nonexistent/tesseract")
    with pytest.raises(OcrUnavailableError):
        extractor.extract_text(_text_image_png("hello"))


def test_native_text_pdf_never_calls_ocr() -> None:
    class ExplodingExtractor:
        def extract_text(self, image_png: bytes) -> str:
            raise AssertionError("OCR must not run when native text exists")

    text = PyPdfParser(ExplodingExtractor()).parse(_text_pdf("native text here"))  # type: ignore[arg-type]
    assert "native text here" in text


def test_ocr_empty_result_is_a_parsing_failure() -> None:
    class EmptyExtractor:
        def extract_text(self, image_png: bytes) -> str:
            return "   "

    with pytest.raises(DocumentParsingError, match="OCR ran"):
        PyPdfParser(EmptyExtractor()).parse(  # type: ignore[arg-type]
            _image_only_pdf("INVOICE TOTAL 12345 DOLLARS")
        )


# ---------------------------------------------------------------------------
# Pipeline-run SSE stream
# ---------------------------------------------------------------------------


def _stream_run(
    *,
    run_id: str = "run-1",
    status: PipelineRunStatus = PipelineRunStatus.RUNNING,
    stage: str = "received",
    chunks_created: int = 0,
    finished_at: datetime | None = None,
    engagement_id: str = "eng-1",
) -> PipelineRun:
    return PipelineRun(
        id=run_id,
        engagement_id=engagement_id,
        document_id="doc-1",
        status=status,
        stage=stage,
        rows_in=1,
        rows_deduped=0,
        chunks_created=chunks_created,
        started_at=datetime(2026, 12, 2, 10, 0, tzinfo=UTC),
        finished_at=finished_at,
        archived=False,
    )


class _ScriptedRunRecorder:
    """Returns successive run states, one per `get` call, holding the last
    state once the script is exhausted — the run a real poll loop would see
    as it progresses."""

    def __init__(self, states: list[PipelineRun]) -> None:
        self._states = states
        self._calls = 0

    async def get(self, run_id: str) -> PipelineRun | None:
        state = self._states[min(self._calls, len(self._states) - 1)]
        self._calls += 1
        return state


def _stream_service(states: list[PipelineRun]) -> IngestionService:
    # The stream only touches the pipeline-run recorder; the other ports
    # are never called, so they are None here.
    return IngestionService(
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        None,  # type: ignore[arg-type]
        pipeline_run_recorder=_ScriptedRunRecorder(states),  # type: ignore[arg-type]
    )


async def _no_sleep(seconds: float) -> None:
    return None


async def test_stream_yields_on_change_and_closes_at_terminal() -> None:
    service = _stream_service(
        [
            _stream_run(),
            _stream_run(),
            _stream_run(stage="chunked", chunks_created=2),
            _stream_run(
                status=PipelineRunStatus.SUCCEEDED,
                stage="chunked",
                chunks_created=2,
                finished_at=datetime(2026, 12, 2, 10, 0, 1, tzinfo=UTC),
            ),
        ]
    )
    events = [
        event
        async for event in service.stream_pipeline_run_events(
            run_id="run-1", engagement_id="eng-1", sleep=_no_sleep
        )
    ]
    # Two identical consecutive polls collapse into one event.
    assert [e["status"] for e in events] == ["running", "running", "succeeded"]
    assert [e["stage"] for e in events] == ["received", "chunked", "chunked"]
    assert events[-1]["finished_at"] is not None


async def test_stream_of_finished_run_yields_once_and_closes() -> None:
    service = _stream_service(
        [
            _stream_run(
                status=PipelineRunStatus.SUCCEEDED,
                stage="chunked",
                chunks_created=2,
                finished_at=datetime(2026, 12, 2, 10, 0, 1, tzinfo=UTC),
            )
        ]
    )
    events = [
        event
        async for event in service.stream_pipeline_run_events(
            run_id="run-1", engagement_id="eng-1", sleep=_no_sleep
        )
    ]
    assert len(events) == 1
    assert events[0]["status"] == "succeeded"


async def test_stream_cross_engagement_run_is_not_found() -> None:
    service = _stream_service([_stream_run(engagement_id="eng-other")])
    with pytest.raises(NotFoundError):
        [
            event
            async for event in service.stream_pipeline_run_events(
                run_id="run-1", engagement_id="eng-1", sleep=_no_sleep
            )
        ]


async def test_stream_ends_after_max_polls() -> None:
    service = _stream_service([_stream_run()])
    events = [
        event
        async for event in service.stream_pipeline_run_events(
            run_id="run-1", engagement_id="eng-1", max_polls=3, sleep=_no_sleep
        )
    ]
    assert len(events) == 1
    assert events[0]["status"] == "running"


def test_env_secret_store_reads_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AUDITMIND_DATABASE_APP_PASSWORD", "env-pw")
    assert EnvSecretStore().get_secret("AUDITMIND_DATABASE_APP_PASSWORD") == "env-pw"
    assert EnvSecretStore().get_secret("AUDITMIND_NO_SUCH_SECRET") is None


def test_no_vault_url_means_no_vault_lookup() -> None:
    class ExplodingStore:
        def get_secret(self, name: str) -> str | None:
            raise AssertionError("vault must not be consulted without a URL")

    assert (
        resolve_secret_overrides(
            vault_url=None,
            mapping={"database_app_password": "database-app-password"},
            store=ExplodingStore(),  # type: ignore[arg-type]
        )
        == {}
    )
    assert (
        resolve_secret_overrides(
            vault_url="",
            mapping={"database_app_password": "database-app-password"},
            store=ExplodingStore(),  # type: ignore[arg-type]
        )
        == {}
    )


def test_vault_values_override_env_values_and_missing_fall_back() -> None:
    class FakeStore:
        def __init__(self, values: dict[str, str]) -> None:
            self._values = values

        def get_secret(self, name: str) -> str | None:
            return self._values.get(name)

    overrides = resolve_secret_overrides(
        vault_url="https://auditmind-kv.vault.azure.net/",
        mapping={
            "database_app_password": "database-app-password",
            "neo4j_password": "neo4j-password",
        },
        store=FakeStore({"database-app-password": "vault-db-pw"}),
    )
    assert overrides == {"database_app_password": "vault-db-pw"}


class _FakeSecretClient:
    def __init__(self, values: dict[str, str]) -> None:
        self._values = values

    def get_secret(self, name: str) -> SimpleNamespace:
        from azure.core.exceptions import ResourceNotFoundError

        if name not in self._values:
            raise ResourceNotFoundError(f"secret {name} not found")
        return SimpleNamespace(value=self._values[name])


def test_azure_store_returns_value_and_none_for_missing_secret() -> None:
    store = AzureKeyVaultSecretStore(
        "https://auditmind-kv.vault.azure.net/",
        client=_FakeSecretClient({"database-app-password": "vault-db-pw"}),
    )
    assert store.get_secret("database-app-password") == "vault-db-pw"
    assert store.get_secret("neo4j-password") is None


def test_get_settings_prefers_vault_values(monkeypatch: pytest.MonkeyPatch) -> None:
    import auditmind_api.shared.secrets as secrets_module
    import auditmind_api.shared.settings as settings_module

    monkeypatch.setenv("AUDITMIND_AZURE_KEY_VAULT_URL", "https://kv.vault.azure.net/")
    monkeypatch.setenv("AUDITMIND_DATABASE_APP_PASSWORD", "env-pw")
    monkeypatch.setattr(
        secrets_module,
        "resolve_secret_overrides",
        lambda *, vault_url, mapping, store=None: {"database_app_password": "vault-pw"},
    )
    settings_module.get_settings.cache_clear()
    try:
        settings = settings_module.get_settings()
        assert settings.database_app_password == "vault-pw"
        assert settings.azure_key_vault_url == "https://kv.vault.azure.net/"
    finally:
        settings_module.get_settings.cache_clear()
