"""Seeded procedure packs (skills) — the built-in version 1 of each
pack, in the same role as ``nodes.default_role_prompts``: the
in-memory fallback a skill resolves to before anyone has created and
promoted a stored version.

Each pack is a named audit procedure with steps, checks, and the
evidence it expects — the Claude Code "skills" pattern at audit
scale. The steps name real checks (journal-population completeness
per ISA 240 (Revised), revenue cut-off, duplicate-payment and
vendor-master testing), not generic advice: a pack is a procedure a
reviewer can follow, not a topic.
"""

from __future__ import annotations

from agent_orchestrator.domain.reasoning import SkillPack, SkillStep

#: The packs that ship with the product. A stored version (created via
#: the API and promoted) replaces the seeded one for that name; the
#: seeded text is never written to the database.
SEEDED_SKILL_PACKS: tuple[SkillPack, ...] = (
    SkillPack(
        id="default-journal-entry-testing",
        name="journal-entry-testing",
        version=1,
        title="Journal entry testing",
        description=(
            "Full-population journal testing under ISA 240 (Revised) / "
            "ASA 240: prove the population is complete, select high-risk "
            "journals, and vouch each one to supporting evidence."
        ),
        steps=(
            SkillStep(
                title="Prove population completeness",
                instruction=(
                    "Reconcile the journal population before testing it: "
                    "count journals and tie total debits and credits back "
                    "to the general ledger for the period. A population "
                    "that does not tie is not tested — it is investigated."
                ),
                checks=(
                    "Journal count matches the source system count.",
                    "Total debits equal total credits and tie to the ledger.",
                ),
            ),
            SkillStep(
                title="Select high-risk journals",
                instruction=(
                    "Select journals posted on weekends or public holidays, "
                    "round-dollar amounts, journals posted by a user who "
                    "does not normally post, and journals in the last three "
                    "days of the period."
                ),
                checks=(
                    "Every selected journal has a recorded selection reason.",
                    "Selection covers all four risk signals, not just one.",
                ),
            ),
            SkillStep(
                title="Vouch each selected journal",
                instruction=(
                    "For each selected journal, trace it to its supporting "
                    "evidence — approval, invoice, contract, or bank "
                    "record — and record the document it was vouched to."
                ),
                checks=(
                    "Each journal cites the evidence it was vouched to.",
                    "A journal with no supporting evidence is an exception, " "not a pass.",
                ),
            ),
            SkillStep(
                title="Test segregation of duties",
                instruction=(
                    "Check the poster and the approver are different people "
                    "for every selected journal. A journal posted and "
                    "approved by the same user is an exception."
                ),
                checks=("Poster and approver differ on every selected journal.",),
            ),
            SkillStep(
                title="Document exceptions",
                instruction=(
                    "Record every exception as a draft finding with its "
                    "citation, its confidence, and what would change the "
                    "conclusion. Do not clear an exception by assertion."
                ),
                checks=(
                    "Every exception has a citation and a confidence.",
                    "No exception is closed without a human decision.",
                ),
            ),
        ),
        expected_evidence=(
            "General ledger extract for the period",
            "Complete journal listing from the source system",
            "Supporting documents for selected journals (approvals, invoices, contracts)",
            "User access list showing who may post and approve journals",
        ),
        status="active",
    ),
    SkillPack(
        id="default-revenue-recognition",
        name="revenue-recognition",
        version=1,
        title="Revenue recognition",
        description=(
            "Revenue testing: tie recorded revenue to contracts and "
            "invoices, test cut-off around period end, and challenge "
            "unusual credit notes and post-period reversals."
        ),
        steps=(
            SkillStep(
                title="Tie revenue to contracts and invoices",
                instruction=(
                    "For sampled revenue lines, trace the amount back to a "
                    "signed contract or order and a matching invoice. "
                    "Revenue with no contract or invoice is an exception."
                ),
                checks=(
                    "Each sampled line cites its contract or invoice.",
                    "Amounts agree to the source document.",
                ),
            ),
            SkillStep(
                title="Test cut-off",
                instruction=(
                    "Test revenue recorded in the last five days of the "
                    "period and the first five days after it: the service "
                    "or delivery date, not the invoice date, decides which "
                    "period it belongs to."
                ),
                checks=(
                    "Each cut-off item cites its delivery or service date.",
                    "Revenue recorded early is an exception.",
                ),
            ),
            SkillStep(
                title="Challenge credit notes and reversals",
                instruction=(
                    "List credit notes and post-period reversals above the "
                    "materiality threshold and ask what each one reverses "
                    "and why. A reversal with no reason is an exception."
                ),
                checks=(
                    "Every material credit note has a recorded reason.",
                    "Reversals are traced to the original revenue line.",
                ),
            ),
            SkillStep(
                title="Check related-party revenue",
                instruction=(
                    "Flag revenue from related parties and check it is "
                    "disclosed and priced on the same terms as unrelated "
                    "revenue. Undisclosed related-party revenue is an "
                    "exception."
                ),
                checks=(
                    "Related-party revenue is identified, not assumed absent.",
                    "Pricing terms are compared to unrelated revenue.",
                ),
            ),
        ),
        expected_evidence=(
            "Revenue listing for the period",
            "Signed contracts or orders for sampled lines",
            "Invoices matching sampled revenue",
            "Credit-note and reversal listings",
            "Related-party register",
        ),
        status="active",
    ),
    SkillPack(
        id="default-vendor-payments",
        name="vendor-payments",
        version=1,
        title="Vendor payments",
        description=(
            "Vendor payment testing: duplicate payments, vendor bank "
            "accounts that match employee accounts, round-dollar and "
            "just-below-threshold payments, and vendor-master changes."
        ),
        steps=(
            SkillStep(
                title="Scan for duplicate payments",
                instruction=(
                    "Match payments on vendor, amount, and date (allowing "
                    "for invoice-number typos): a second payment of the "
                    "same invoice, or the same amount to the same vendor "
                    "on the same day, is an exception."
                ),
                checks=(
                    "Every duplicate candidate cites both payments.",
                    "A genuine duplicate is an exception, not a note.",
                ),
            ),
            SkillStep(
                title="Match vendor bank accounts to employees",
                instruction=(
                    "Compare vendor bank-account numbers against employee "
                    "bank-account numbers. A match is a high-risk "
                    "exception and goes to the adjudicator, not the "
                    "ordinary queue."
                ),
                checks=(
                    "The comparison ran over the full vendor and employee lists.",
                    "Every match is recorded with both accounts cited.",
                ),
            ),
            SkillStep(
                title="Test round-dollar and threshold payments",
                instruction=(
                    "Flag round-dollar payments and payments just below an "
                    "approval threshold. Each one needs a business reason "
                    "in the evidence — round numbers with no reason are "
                    "exceptions."
                ),
                checks=(
                    "Each flagged payment has a recorded reason or is an exception.",
                    "Thresholds used are the engagement's actual approval limits.",
                ),
            ),
            SkillStep(
                title="Review vendor-master changes",
                instruction=(
                    "List vendor-master changes in the period — new vendors, "
                    "changed bank accounts, changed addresses — and check "
                    "each change was approved by someone other than the "
                    "person who made it."
                ),
                checks=(
                    "Every bank-account change has an approver distinct from the maker.",
                    "New vendors created and paid in the same period are flagged.",
                ),
            ),
        ),
        expected_evidence=(
            "Vendor payment listing for the period",
            "Vendor master file and change log",
            "Employee bank-account list",
            "Approval thresholds for the engagement",
        ),
        status="active",
    ),
)


def seeded_skill_names() -> tuple[str, ...]:
    """The names of the packs that ship with the product."""
    return tuple(pack.name for pack in SEEDED_SKILL_PACKS)


def default_skill_pack(name: str) -> SkillPack | None:
    """The seeded version-1 pack for ``name``, or ``None`` when no pack
    ships under that name."""
    for pack in SEEDED_SKILL_PACKS:
        if pack.name == name:
            return pack
    return None
