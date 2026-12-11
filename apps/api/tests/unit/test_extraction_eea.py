"""EEA test — end-to-end extraction accuracy per document type, measured on the
labelled sample documents.

The labels live in ``sample-data/extraction-labels.json`` (created by the
AuditMind contributor from the sample set itself — see the ``_note`` field in
that file). This test re-measures EEA on every run, so a regression in the
extractor shows up here first. The sample is small (3 labelled invoices), so
the honest statement is "100% on 3 labelled invoices", not a general accuracy
claim — the plan's >=98% EEA target needs a 200-document held-out set, which
does not exist yet (see docs/engineering/PHASE1_WAVE1_INGESTION.md).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from measure_eea import measure_eea  # noqa: E402


def test_eea_on_labelled_sample_invoices() -> None:
    manifest = json.loads((REPO_ROOT / "sample-data" / "manifest.json").read_text())
    report = measure_eea(
        labels_path=REPO_ROOT / "sample-data" / "extraction-labels.json",
        documents_dir=REPO_ROOT / "sample-data" / "documents",
        vendor_master=frozenset(manifest["vendors"]),
    )

    invoice = report["per_type"]["invoice"]
    assert invoice["total"] == 3
    assert invoice["exact"] == 3
    assert invoice["eea"] == 1.0
    assert report["failures"] == []
    for field, counts in report["per_field"].items():
        assert counts["accuracy"] == 1.0, f"field {field} is not exact on the sample"


def test_eea_counts_a_reconciliation_failure_as_not_exact() -> None:
    """The EEA definition is strict on purpose: a document whose fields are
    all correct but whose arithmetic does not reconcile is NOT exact. Prove
    it by measuring with a vendor master that excludes Acme — the Acme
    invoice then fails vendor reconciliation and drops out of the exact set."""
    manifest = json.loads((REPO_ROOT / "sample-data" / "manifest.json").read_text())
    vendors_without_acme = frozenset(v for v in manifest["vendors"] if "Acme" not in v)
    report = measure_eea(
        labels_path=REPO_ROOT / "sample-data" / "extraction-labels.json",
        documents_dir=REPO_ROOT / "sample-data" / "documents",
        vendor_master=vendors_without_acme,
    )

    invoice = report["per_type"]["invoice"]
    assert invoice["exact"] == 2  # the Acme invoice is no longer exact
    assert invoice["eea"] == 2 / 3
    assert len(report["failures"]) == 1
    assert report["failures"][0]["filename"] == "invoice-acme-supplies-inv-77821.txt"
