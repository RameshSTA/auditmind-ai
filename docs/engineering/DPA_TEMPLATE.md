# Data Processing Addendum — Template

> **Status: template, not legal advice.** This document is a starting point
> for AuditMind AI's data processing terms with an Australian customer. It
> must be reviewed and adapted by counsel before it is attached to any
> agreement. Bracketed items `[like this]` must be filled in per customer.
> Nothing in this template creates a binding obligation until it is signed
> as part of a services agreement.

## 1. Parties and scope

- **Processor:** [AuditMind AI Pty Ltd / entity name, ABN, address] —
  provides the audit-intelligence platform (the "Services").
- **Controller:** [Customer legal name, ABN, address] — the audit firm or
  organisation whose engagement data is processed.
- This Addendum applies to all Personal Information the Processor processes
  on the Controller's behalf in connection with the Services, and prevails
  over conflicting terms in the services agreement to the extent of the
  conflict.

## 2. Definitions

"Personal Information", "Sensitive Information", "APPs", "Eligible Data
Breach" and related terms have the meanings in the *Privacy Act 1988*
(Cth). "Engagement Data" means the documents, transactions, and findings
the Controller uploads to an engagement, including any Personal Information
they contain.

## 3. Processing instructions

3.1 The Processor processes Engagement Data only on the Controller's
documented instructions (the Services as configured for that engagement),
and only to provide the Services — including ingestion, risk scoring,
retrieval-augmented answering, report generation, and the audit trail.
3.2 The Processor must not use Engagement Data to train models, improve
other customers' services, or for any purpose outside the Services.
3.3 The Processor must promptly inform the Controller if an instruction
appears to infringe the APPs or other applicable law.

## 4. Data location and sub-processors

4.1 **Location.** Engagement Data is hosted in Australia (Azure Australia
East / Sydney, `australiaeast`; AWS equivalent `ap-southeast-2` if the
stack is ported). The Processor must not transfer Engagement Data outside
Australia without the Controller's prior written consent, except as
required by law (in which case clause 9 applies).
4.2 **Sub-processors.** The Processor uses the following sub-processors:
[Microsoft Azure (hosting, Australia East); Neo4j (self-hosted in the same
region — no managed service); LLM provider — see clause 5]. The Processor
must give the Controller at least [30] days' notice before engaging a new
sub-processor, and the Controller may object on reasonable grounds.
4.3 Each sub-processor is bound by written terms no less protective than
this Addendum.

## 5. AI / LLM processing

5.1 Where the Services send text to a language-model provider, the text
is first passed through the platform's guarded LLM client, which screens
for prompt injection and redacts PII-shaped tokens (email, phone, SSN-
shaped, grouped TFN, dashed BSB, Luhn-valid card numbers) before the
provider is contacted. Strict mode (block on any detected PII instead of
redacting) is available per engagement.
5.2 **Known limits (disclosed, not warranted away):** a bare 9-digit TFN
and a Medicare number are not covered by the redaction patterns; the scan
is pattern-based, not a classifier. The Controller is responsible for
deciding whether strict mode is required for its engagements.
5.3 The Processor must not permit the LLM provider to retain prompts or
use them for training; the provider's data-processing terms must be
provided to the Controller on request.

## 6. Security

The Processor must maintain technical and organisational measures
appropriate to the risk, including: encryption in transit (TLS 1.2+) and
at rest; least-privilege database access with row-level security per
engagement; append-only, hash-chained audit trail (SHA-256, per
engagement) with a verify endpoint; role-based access with four-eyes
sign-off on findings and reports; and access logging. The Processor must
notify the Controller of material changes to these measures.

## 7. Confidentiality and personnel

Personnel with access to Engagement Data are bound by confidentiality
obligations and are authorised on a need-to-know basis. Access is revoked
promptly when no longer required.

## 8. Audit and records

8.1 The Processor maintains the hash-chained audit trail of who (or what)
did what, per engagement, for the retention period in clause 10, and
provides the Controller with access to its engagement's trail on request.
8.2 The Controller (or its appointed auditor, under confidentiality) may
audit the Processor's compliance with this Addendum on [30] days' notice,
no more than [once] per [12 months], except where a regulator requires
otherwise.

## 9. Data breaches

9.1 The Processor must notify the Controller without undue delay (and in
any event within [48] hours) after becoming aware of an Eligible Data
Breach affecting Engagement Data, with the information reasonably available
at the time and updates as it becomes available.
9.2 The parties will cooperate on assessment, containment, and any
notification to the OAIC or affected individuals, with the Controller
deciding the content of notifications about its data.

## 10. Retention and return / deletion

10.1 Audit-trail retention defaults to **7 years** per engagement and is
configurable (1–10 years) by the Controller's Compliance Manager / CAE.
10.2 On termination of the Services (or on the Controller's written
instruction), the Processor must return or securely delete Engagement
Data within [30] days, except where retention is required by law or by
the retention setting in clause 10.1, in which case the data remains
subject to this Addendum until deleted.
10.3 **Status note:** the retention period is a persisted setting in the
platform today; the automated deletion job that enforces it is not yet
built. Until it is, deletion on termination is performed manually by the
Processor and confirmed in writing.

## 11. International transfers

No transfer of Engagement Data outside Australia is permitted without the
Controller's prior written consent and, where the APPs require it, steps
to ensure the overseas recipient does not breach the APPs (APP 8).

## 12. Liability and term

12.1 This Addendum forms part of the services agreement and terminates
when that agreement terminates, except clauses 9, 10, and 11, which
survive for so long as the Processor holds Engagement Data.
12.2 Liability under this Addendum is subject to the liability cap and
exclusions in the services agreement, except to the extent the *Privacy
Act 1988* (Cth) provides otherwise.

---

*Template prepared as part of AuditMind AI Phase 1 Wave 3 (AU hosting
readiness). Review by counsel required before use.*
