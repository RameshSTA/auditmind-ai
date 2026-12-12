"""Regression: FastAPI provider functions called directly must pass every ``Depends`` parameter.

``get_risk_service(session)`` left ``settings`` and ``bearer_token`` as raw ``Depends`` objects, so
every Xero/accounting sync endpoint failed with "'Depends' object has no attribute ..." (HTTP 500).
Providers are only resolved by FastAPI when it calls them; a direct call must supply every
dependency-injected argument explicitly.
"""

import ast
from pathlib import Path

COMPOSITION = Path(__file__).resolve().parents[2] / "src" / "auditmind_api" / "composition"
PROVIDERS = {"get_risk_service", "get_ingestion_service"}
REQUIRED = {"settings", "bearer_token"}


def test_provider_direct_calls_pass_all_dependencies() -> None:
    offenders: list[str] = []
    for path in sorted(COMPOSITION.glob("*.py")):
        for node in ast.walk(ast.parse(path.read_text())):
            if (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Name)
                and node.func.id in PROVIDERS
            ):
                passed = {kw.arg for kw in node.keywords if kw.arg}
                if not REQUIRED <= passed:
                    offenders.append(f"{path.name}:{node.lineno}")
    assert not offenders, f"provider called without settings/bearer_token: {offenders}"
