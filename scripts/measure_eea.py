"""EEA measurement — end-to-end extraction accuracy per document type.

EEA is the audit metric for ingestion (Phase 1, item 1): the share of labelled
documents where EVERY labelled required field is extracted exactly correctly
AND every applicable reconciliation check passes. One wrong field, or one
failed reconciliation, fails the whole document — that strictness is the
point: an auditor cannot auto-post a document that is 4/5 right.

Run: ``python scripts/measure_eea.py`` from the repo root. Exit code 0 when
the report prints (a low EEA is a result, not a crash — it must be visible,
not hidden by a failing script).

Ground truth lives in ``sample-data/extraction-labels.json`` — labels created
by the AuditMind contributor from the sample set itself (see the ``_note``
field in that file). Only invoice documents are labelled; other sample
document types carry no invoice fields, so their EEA is reported as n/a.
"""

from __future__ import annotations

import json
import sys
from collections import defaultdict
from datetime import date
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "apps" / "api" / "src"))

from auditmind_api.ingestion.application.extraction import (  # noqa: E402
    extract_invoice_fields,
    reconcile_invoice,
)


def _load_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))  # type: ignore[no-any-return]


def measure_eea(*, labels_path: Path, documents_dir: Path, vendor_master: frozenset[str]) -> dict:
    """Runs the extractor over every labelled document and returns the EEA
    report: per-type EEA plus per-field accuracy and the failing documents."""
    labels = _load_json(labels_path)
    per_type: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "exact": 0})
    field_totals: dict[str, dict[str, int]] = defaultdict(lambda: {"total": 0, "correct": 0})
    failures: list[dict[str, object]] = []

    for doc in labels["documents"]:
        doc_type = doc["document_type"]
        expected = doc["expected"]
        text = (documents_dir / doc["filename"]).read_text(encoding="utf-8")
        extraction = extract_invoice_fields(text)
        reconciliation = reconcile_invoice(
            extraction, vendor_master=vendor_master, today=date(2026, 3, 1)
        )
        per_type[doc_type]["total"] += 1

        field_errors: list[str] = []

        def check(field: str, actual: object, wanted: object) -> None:
            field_totals[field]["total"] += 1
            if actual == wanted:
                field_totals[field]["correct"] += 1
            else:
                field_errors.append(f"{field}: got {actual!r}, expected {wanted!r}")

        check("vendor", extraction.vendor.value if extraction.vendor else None, expected["vendor"])
        check(
            "invoice_number",
            extraction.invoice_number.value if extraction.invoice_number else None,
            expected["invoice_number"],
        )
        check(
            "invoice_date",
            extraction.invoice_date.value.isoformat() if extraction.invoice_date else None,
            expected["invoice_date"],
        )
        check(
            "total",
            str(extraction.total.value) if extraction.total else None,
            expected["total"],
        )
        check(
            "subtotal",
            str(extraction.subtotal.value) if extraction.subtotal else None,
            expected["subtotal"],
        )
        if expected["tax"] is None:
            check("tax", None if extraction.tax is None else "present", None)
        else:
            tax = extraction.tax.value if extraction.tax else None
            check(
                "tax",
                (
                    {"label": tax.label, "rate": str(tax.rate), "amount": str(tax.amount)}
                    if tax
                    else None
                ),
                expected["tax"],
            )
        actual_lines = [
            {
                "description": item.description,
                "quantity": item.quantity,
                "amount": str(item.amount),
            }
            for item in extraction.line_items
        ]
        check("line_items", actual_lines, expected["line_items"])

        if not field_errors and reconciliation.passed:
            per_type[doc_type]["exact"] += 1
        else:
            failures.append(
                {
                    "filename": doc["filename"],
                    "field_errors": field_errors,
                    "reconciliation_failures": [
                        c.detail for c in reconciliation.failures
                    ],
                }
            )

    per_type_eea = {
        doc_type: {
            "total": counts["total"],
            "exact": counts["exact"],
            "eea": (counts["exact"] / counts["total"]) if counts["total"] else None,
        }
        for doc_type, counts in sorted(per_type.items())
    }
    return {
        "per_type": per_type_eea,
        "per_field": {
            field: {
                "total": counts["total"],
                "correct": counts["correct"],
                "accuracy": (
                    counts["correct"] / counts["total"] if counts["total"] else None
                ),
            }
            for field, counts in sorted(field_totals.items())
        },
        "failures": failures,
    }


def main() -> int:
    manifest = _load_json(REPO_ROOT / "sample-data" / "manifest.json")
    report = measure_eea(
        labels_path=REPO_ROOT / "sample-data" / "extraction-labels.json",
        documents_dir=REPO_ROOT / "sample-data" / "documents",
        vendor_master=frozenset(manifest["vendors"]),
    )
    print("End-to-end extraction accuracy (EEA) — sample documents")
    print("Labels: sample-data/extraction-labels.json (created from the sample set itself)")
    print()
    for doc_type, counts in report["per_type"].items():
        eea = counts["eea"]
        eea_str = f"{eea:.1%}" if eea is not None else "n/a"
        print(f"  {doc_type}: EEA {eea_str} ({counts['exact']}/{counts['total']} exact)")
    print()
    print("Per-field accuracy:")
    for field, counts in report["per_field"].items():
        accuracy = counts["accuracy"]
        acc_str = f"{accuracy:.1%}" if accuracy is not None else "n/a"
        print(f"  {field}: {acc_str} ({counts['correct']}/{counts['total']})")
    if report["failures"]:
        print()
        print("Failing documents:")
        for failure in report["failures"]:
            print(f"  {failure['filename']}")
            for error in failure["field_errors"]:  # type: ignore[union-attr]
                print(f"    field: {error}")
            for detail in failure["reconciliation_failures"]:  # type: ignore[union-attr]
                print(f"    reconciliation: {detail}")
    else:
        print()
        print("No failing documents.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
