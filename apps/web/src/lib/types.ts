/**
 * Response types mirroring the FastAPI backend's hand-written response builders in
 * apps/api/src/auditmind_api/main.py (`_finding_response`, `_anomaly_response`, etc.).
 *
 * The eventual end state is a client TYPE-GENERATED from the OpenAPI spec, so a backend contract
 * change becomes a compile error here. That generator is deferred for now — these are
 * hand-written to match the current shapes exactly. They live in one file so the eventual swap to
 * generated types is a single-file replacement, and so any drift shows up as a type error in the
 * BFF handlers that consume them, not at runtime in front of a user.
 */

export interface Membership {
  engagement_id: string;
  name: string;
  role: string;
}

/** Mirrors `AuthIdentityResponse` (identity/interface/schemas.py) — the shape both
 * `POST /v1/auth/register` and `POST /v1/auth/login` return. */
export interface AuthIdentity {
  subject: string;
  display_name: string;
  email: string;
  engagement_id: string | null;
  role: string | null;
  /** True when the password step passed but a second factor is still required — no session
   * exists yet; complete it with the challenge id. */
  mfa_required?: boolean;
  mfa_challenge_id?: string | null;
  /** The refresh-token session issued on a completed sign-in (shown once, stored by the BFF
   * in an httpOnly cookie, never exposed to client JS). */
  refresh_token?: string | null;
  session_id?: string | null;
}

/** One SSO provider's configuration state — drives whether its login button is enabled. */
export interface SsoProviderStatus {
  provider: string;
  configured: boolean;
}

export interface PasskeySummary {
  credential_id: string;
  name: string;
  transports: string[];
  sign_count: number;
  created_at: string | null;
  last_used_at: string | null;
}

export interface SessionSummary {
  session_id: string;
  device_label: string;
  ip_address: string;
  created_at: string;
  expires_at: string;
  revoked: boolean;
}

export interface TotpStatus {
  enabled: boolean;
  enrolment_in_progress: boolean;
  recovery_codes_remaining: number;
  /** True when the stored secret is not yet encrypted under the current Fernet key — it
   * still works, and is re-encrypted automatically on the next successful verification. */
  key_rotation_pending: boolean;
}

/** The professional roles a self-service signup may choose from — Admin, Compliance Manager
 * and CAE are excluded (governance roles, granted by an existing administrator, never
 * self-claimed). Mirrors `SELF_SERVICE_ROLES` (identity/application/services.py). */
export const SIGNUP_ROLES: ReadonlyArray<{ value: string; label: string; description: string }> = [
  {
    value: "Auditor",
    label: "Auditor",
    description: "Evidence review, control testing, and findings sign-off.",
  },
  {
    value: "FraudAnalyst",
    label: "Fraud & Forensic Analyst",
    description: "Anomaly triage, investigations, and findings sign-off.",
  },
];

export type FindingSeverity = "critical" | "high" | "medium" | "low";
export type FindingStatus = "draft" | "confirmed" | "rejected";

export interface Finding {
  id: string;
  engagement_id: string;
  control_id: string | null;
  title: string;
  description: string;
  severity: FindingSeverity;
  status: FindingStatus;
  created_by: string;
  disposition_reason: string | null;
  reviewed_by: string | null;
  // Wave 1 cost attribution (agent-drafted findings only): the serving model alias, that
  // single call's priced cost, and whether a fallback served it. Manual findings carry
  // null / null / false.
  ai_model_alias: string | null;
  ai_cost_usd: number | null;
  ai_fallback_used: boolean;
}

export interface FindingEvidence {
  id: string;
  chunk_id: string;
  citation_text: string;
  /** Wave A — the image document behind the citation, and the cited
   * span's bounding box on its page. Null on text-only evidence. */
  document_id: string | null;
  bbox: {
    page_number: number;
    x0: number;
    y0: number;
    x1: number;
    y1: number;
  } | null;
}

export interface DocumentSummary {
  id: string;
  original_filename: string;
  status: string;
  mime_type: string;
  /** Wave A — true when the document is image evidence. */
  is_image: boolean;
  duplicate_of: string | null;
}

/** Wave A — image provenance for one image document (apps/api ingestion). */
export interface ImageAsset {
  document_id: string;
  width: number;
  height: number;
  image_format: string;
  exif: Record<string, string>;
  deskew_applied: boolean;
  photo_of_document: boolean;
  ocr_mean_confidence: number | null;
  has_thumbnail: boolean;
  has_preview: boolean;
  created_at: string;
}

/** Wave A — one member of an uploaded ZIP archive. */
export interface ArchiveMember {
  id: string;
  member_filename: string;
  member_mime_type: string;
  member_sha256: string;
  child_document_id: string | null;
  status: string;
  error: string | null;
  created_at: string;
}

/** Wave A — the formats the unified ingestion path accepts. */
export interface SupportedFormats {
  mime_types: string[];
  image_mime_types: string[];
  max_upload_size_bytes: number;
  max_archive_members: number;
  max_archive_member_bytes: number;
}

/* ------------------------------------------------------------------ */

/**
 * Wave 7 — layout-aware multimodal parsing. Mirrors the layout domain
 * (apps/api ingestion/domain/layout.py) and the layout router responses.
 * Coordinates are normalised (0..1, origin top-left); a citation is a page
 * + bounding box, never just a chunk id.
 */
export interface LayoutBoundingBox {
  page_number: number;
  x0: number;
  y0: number;
  x1: number;
  y1: number;
}

export interface LayoutCell {
  row: number;
  col: number;
  text: string;
  bbox: LayoutBoundingBox;
  confidence: number;
  is_merged_header: boolean;
  is_empty: boolean;
  is_chart_estimate: boolean;
}

export interface LayoutTable {
  bbox: LayoutBoundingBox;
  rows: LayoutCell[][];
  confidence: number;
  header_rows: number;
}

export interface LayoutBlock {
  kind: string;
  text: string;
  bbox: LayoutBoundingBox;
  confidence: number;
  char_start: number;
  char_end: number;
}

export interface LayoutPage {
  page_number: number;
  source: string;
  text: string;
  blocks: LayoutBlock[];
  tables: LayoutTable[];
  mean_confidence: number;
  handwriting: string;
}

export interface DocumentLayout {
  document_id: string;
  backend: string;
  overall_confidence: number;
  has_handwriting: boolean;
  chart_estimate_count: number;
  vision_threshold: number;
  error: string | null;
  pages: LayoutPage[];
}

export interface FieldSource {
  page_number: number | null;
  bbox: LayoutBoundingBox | null;
  text: string | null;
  block_kind: string | null;
  is_handwriting: boolean;
  is_chart_estimate: boolean;
  routing: string;
}

export interface DocumentExtraction {
  document_id: string;
  document_type: string;
  routing: string;
  routing_reasons: string[];
  verified: boolean;
  reconciliation_passed: boolean;
  reconciliation_failures: string[];
  fields: Record<string, unknown>;
  field_confidences: Record<string, number>;
  /** Wave 7 — the source snippet beside every extracted value. */
  field_sources: Record<string, FieldSource>;
  line_items: Record<string, unknown>[];
  created_at: string;
}

export interface VisionDisagreement {
  field_or_region: string;
  first_value: string;
  second_value: string;
  note: string;
}

export interface VisionReading {
  id: string;
  document_id: string;
  page_number: number;
  status: string;
  model_alias: string;
  llm_used: boolean;
  /** A second reading, never ground truth — shown beside every reading. */
  is_second_reading: boolean;
  first_text: string;
  second_text: string;
  disagreements: VisionDisagreement[];
  note: string;
  created_at: string | null;
}

export interface ParseReviewItem {
  id: string;
  document_id: string;
  engagement_id: string;
  item_kind: string;
  field_name: string;
  reason: string;
  confidence: number;
  snippet: {
    page_number: number;
    bbox: LayoutBoundingBox;
    text: string;
    block_kind: string;
  } | null;
  status: string;
  resolution: string | null;
  resolved_by: string | null;
  created_at: string | null;
  resolved_at: string | null;
}

export interface ParserBackendStatus {
  backend: string;
  active: boolean;
  configured: boolean;
  detail: string;
}

export interface ParserBackends {
  backends: ParserBackendStatus[];
  vision: {
    enabled: boolean;
    model_alias: string;
    fallback_alias: string;
    threshold: number;
    gateway_configured: boolean;
    note: string;
  };
}

export interface SearchResult {
  chunk_id: string;
  document_id: string;
  text: string;
  rank: number;
}

export type AnomalyStatus = "open" | "true_positive" | "false_positive";

export interface Anomaly {
  id: string;
  engagement_id: string;
  anomaly_type: string;
  severity: FindingSeverity;
  status: AnomalyStatus;
  transaction_id: string | null;
  details: Record<string, unknown>;
  reviewed_by: string | null;
  /** The auditor's reason for a dismissal — required by the API, feeds the feedback loop. */
  disposition_reason: string | null;
  /** Wave 8: ACFE-benchmark cost of waiting on this anomaly (months undetected × $9,900/month), or null when it has none. */
  cost_of_waiting?: Record<string, unknown> | null;
}

/** Wave 8 — one engine-produced driver behind an anomaly explanation. The
 *  LLM may only verbalise these drivers, citing `[driver:<id>]`; a citation
 *  to any other id is a defect (the API validates verbalisations). */
export interface AnomalyExplanationDriver {
  driver_id: string;
  label: string;
  text: string;
  evidence: Record<string, unknown>;
}

export interface AnomalyExplanationSourceLink {
  kind: string;
  subject_id: string;
  label: string;
}

/** Wave B — the LLM verbalisation of one anomaly explanation, behind the
 *  per-engagement toggle. `used` means the model produced `text`; an
 *  abstention carries `text: null` with the reason, and the deterministic
 *  verbalisation stays the fallback. */
export interface LlmVerbalisation {
  enabled: boolean;
  eval_pending: boolean;
  used: boolean;
  text: string | null;
  model_alias: string;
  prompt_version: string;
  cost_usd: number | null;
  abstained: boolean;
  abstention_reason: string | null;
  fallback_used: boolean;
  offending_driver_ids: string[];
  offending_numbers: string[];
}

/** Wave 8 — the explanation for one flagged anomaly: plain-language summary,
 *  engine drivers with their numbers, links to the exact ledger lines, what
 *  would disprove it, confidence with a "why not higher/lower" note, and the
 *  ACFE-benchmark cost of waiting. Deterministic — no LLM is involved in
 *  producing it, so no reason can be invented. */
export interface AnomalyExplanation {
  anomaly_id: string;
  engagement_id: string;
  anomaly_type: string;
  severity: string;
  status: string;
  transaction_id: string | null;
  summary: string;
  verbalisation: string;
  /** The LLM leg's attempt, only when the caller asked for it (`?llm=true`);
   *  null otherwise. */
  llm_verbalisation: LlmVerbalisation | null;
  drivers: AnomalyExplanationDriver[];
  numbers: Record<string, unknown>;
  source_links: AnomalyExplanationSourceLink[];
  counter_evidence: string[];
  confidence: string;
  confidence_note: string;
  cost_of_waiting: Record<string, unknown> | null;
  generated_at: string;
}

/** Wave 8 — the stored second-model challenge for one finding (challenger
 *  activity, plus the adjudication when the challenger disagreed). */
export interface FindingChallengeResponse {
  challenge: SubagentActivity;
  adjudication: SubagentActivity | null;
  routed_to_adjudicator: boolean;
}

export interface RiskScore {
  id: string;
  engagement_id: string;
  subject_type: string;
  subject_id: string;
  score: string;
  score_version: string;
  contributing_factors: Record<string, unknown>;
  computed_at: string;
}

export interface TransactionRecord {
  id: string;
  engagement_id: string;
  source_system: string;
  amount: string;
  currency: string;
  transaction_date: string;
}

export interface RejectedTransactionRow {
  row_number: number;
  reason: string;
}

export interface TransactionFileImportResult {
  filename: string;
  total_rows: number;
  imported_count: number;
  rejected_rows: RejectedTransactionRow[];
}

export interface Report {
  id: string;
  engagement_id: string;
  version: number;
  generated_by: string;
  generated_at: string;
  finding_ids: string[];
  body_markdown: string;
  exported_uri: string | null;
  /** Phase 5 approval state: draft / approved / rejected. */
  status: string;
  reviewed_by: string | null;
  reviewed_at: string | null;
}

export interface Vendor {
  id: string;
  name: string;
  normalized_name: string;
  transaction_count: number;
  total_amount_by_currency: Record<string, string>;
  bank_account_last4: string | null;
  created_by: string | null;
  approved_by: string | null;
  created_date: string | null;
}

export interface VendorTransaction {
  transaction_id: string;
  amount: string;
  currency: string;
  transaction_date: string;
}

export interface VendorNetwork extends Vendor {
  transactions: VendorTransaction[];
}

export type HitlDecision = "approve" | "reject" | "edit";

export interface HitlInterrupt {
  id: string;
  run_id: string;
  engagement_id: string;
  step_name: string;
  decision: HitlDecision | null;
  reviewer_id: string | null;
  reason: string | null;
  created_at: string | null;
  resolved_at: string | null;
}

export type MessageRole = "user" | "assistant";
export type MessageType = "text" | "action_result" | "run_reference";

export interface RayMessage {
  id: string;
  engagement_id: string;
  user_id: string;
  role: MessageRole;
  message_type: MessageType;
  content: string;
  run_id: string | null;
  metadata: Record<string, unknown> | null;
  created_at: string | null;
}

export interface EngagementRosterEntry {
  user_id: string;
  display_name: string;
  email: string;
  role: string;
  granted_at: string;
}

export type InvestigationStatus = "open" | "closed";
export type InvestigationSubjectType = "finding" | "anomaly" | "transaction";

export interface Investigation {
  id: string;
  engagement_id: string;
  title: string;
  description: string;
  status: InvestigationStatus;
  created_by: string;
  created_at: string;
  closed_by: string | null;
  closed_at: string | null;
  conclusion: string | null;
}

export interface InvestigationItem {
  id: string;
  investigation_id: string;
  subject_type: InvestigationSubjectType;
  subject_id: string;
  added_by: string;
  added_at: string;
  note: string | null;
}

export interface UseCaseOutcomeCounts {
  use_case: string;
  status_counts: Record<string, number>;
}

export interface ApprovalRateEstimate {
  point_estimate: number;
  ci_low: number;
  ci_high: number;
  sample_size: number;
}

export interface EvaluationMetrics {
  total_runs: number;
  run_status_counts: Record<string, number>;
  use_case_breakdown: UseCaseOutcomeCounts[];
  total_interrupts: number;
  open_interrupts: number;
  resolved_interrupts: number;
  decision_counts: Record<string, number>;
  recent_reject_edit_reasons: HitlInterrupt[];
  approval_rate: ApprovalRateEstimate | null;
}

export interface IsolationForestValidation {
  roc_auc_mean: number;
  roc_auc_std: number;
  precision_at_p90_mean: number;
  recall_at_p90_mean: number;
  fold_count: number;
}

export interface HdbscanStabilityResult {
  noise_fraction_mean: number;
  noise_fraction_std: number;
  cluster_count_mean: number;
  resample_count: number;
}

export interface CombinerAblationEntry {
  signal_name: string;
  auc_without_signal: number;
  delta: number;
}

export interface ModelValidationResult {
  transaction_count: number;
  flagged_count: number;
  isolation_forest: IsolationForestValidation | null;
  hdbscan_stability: HdbscanStabilityResult | null;
  baseline_combined_auc: number | null;
  combiner_ablation: CombinerAblationEntry[];
}

/* ------------------------------------------------------------------ */
/* Pipeline, data quality, evals and prompts — the engine behind the */
/* audit flows (Evidence, Evaluation, Ray).                       */
/* ------------------------------------------------------------------ */

/** Mirrors `_pipeline_run_response` (apps/api ingestion/interface/router.py). */
export type PipelineRunStatus = "pending" | "running" | "succeeded" | "failed";

export interface PipelineRun {
  id: string;
  engagement_id: string;
  document_id: string;
  status: PipelineRunStatus;
  stage: string;
  rows_in: number;
  rows_deduped: number;
  chunks_created: number;
  error: string | null;
  started_at: string;
  finished_at: string | null;
  archived: boolean;
}

/** Mirrors `catalog` (apps/api catalog) — a dataset as the catalog lists it. */
export interface CatalogDataset {
  key: string;
  name: string;
  kind: string;
  row_count: number;
  owner: string | null;
  description: string | null;
  tags: string[];
}

export interface DatasetColumn {
  name: string;
  type: string;
  description: string;
}

export interface DatasetDetail extends CatalogDataset {
  columns: DatasetColumn[];
  sample_rows: Record<string, unknown>[];
  status_breakdown: Record<string, number>;
}

export interface LineageNode {
  id: string;
  type: string;
  label: string;
  count: number;
}

export interface LineageEdge {
  source: string;
  target: string;
  label: string;
  count: number;
}

export interface LineageGraph {
  nodes: LineageNode[];
  edges: LineageEdge[];
}

/** The animated knowledge graph — nodes + edges exactly as the API returns them. */
export type KnowledgeGraphNodeType = "document" | "vendor" | "transaction" | "finding";

export interface KnowledgeGraphNode {
  id: string;
  type: KnowledgeGraphNodeType;
  label: string;
  risk: string | null;
  detail: Record<string, string>;
}

export interface KnowledgeGraphEdge {
  source: string;
  target: string;
  label: string;
  weight: number;
}

export interface KnowledgeGraph {
  nodes: KnowledgeGraphNode[];
  edges: KnowledgeGraphEdge[];
  /** "neo4j", or "postgres-fallback" when Neo4j was unreachable. */
  source: string;
  truncated: boolean;
  total_nodes: number;
  counts: Record<string, number>;
}

export interface NodeLineageStage {
  key: string;
  label: string;
  count: number;
  items: Record<string, string>[];
}

export interface NodeLineage {
  node: { id: string; type: string; label: string };
  stages: NodeLineageStage[];
}

/** Mirrors `retrieval.embedding_jobs` — one async embedding run, with retry state. */
export interface EmbeddingJob {
  job_id: string;
  document_id: string;
  status: "pending" | "running" | "succeeded" | "failed";
  embedded_count: number;
  error: string | null;
  retry_count: number;
  next_attempt_at: string | null;
  created_at: string | null;
  finished_at: string | null;
}

/** Mirrors `query` (apps/api query) — a parameterised query template. */
export interface TemplateParam {
  name: string;
  type: "string" | "integer" | "number";
  description: string;
  required: boolean;
  default: unknown;
  minimum: number | null;
  maximum: number | null;
}

export interface QueryTemplate {
  key: string;
  name: string;
  description: string;
  params: TemplateParam[];
  keywords: string[];
}

export interface QueryResult {
  template_key: string;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  duration_ms: number;
}

export interface AskResult {
  routed: boolean;
  template_key: string | null;
  template_name?: string;
  params?: Record<string, unknown>;
  columns?: string[];
  rows?: Record<string, unknown>[];
  row_count?: number;
  message?: string;
}

export interface SavedQuery {
  id: string;
  engagement_id: string;
  template_key: string;
  name: string;
  params: Record<string, unknown>;
  created_by: string;
  created_at: string | null;
}

export interface QueryRun {
  id: string;
  engagement_id: string;
  template_key: string;
  params: Record<string, unknown>;
  saved_query_id: string | null;
  row_count: number;
  duration_ms: number;
  status: string;
  error: string | null;
  run_by: string;
  created_at: string | null;
}

export type NotebookCellKind = "markdown" | "query" | "hybrid_search" | "agent" | "chart";

export interface NotebookCell {
  id: string;
  notebook_id: string;
  position: number;
  kind: NotebookCellKind;
  content: Record<string, unknown>;
  created_at: string | null;
  updated_at: string | null;
}

export interface Notebook {
  id: string;
  engagement_id: string;
  title: string;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
  cells?: NotebookCell[];
}

export interface CellRun {
  id: string;
  cell_id: string;
  status: string;
  result: Record<string, unknown>;
  error: string | null;
  duration_ms: number;
  run_by: string;
  created_at: string | null;
}

/**
 * Mirrors `get_document_lineage` (ingestion/interface/router.py) — the field names are the
 * backend's actual ones (`original_filename`, `mime_type`, `document_id`), not shortened forms.
 */
export interface LineageChunk {
  id: string;
  chunk_index: number;
  text: string;
  char_start: number;
  char_end: number;
  created_at: string;
}

export interface DocumentLineage {
  document_id: string;
  engagement_id: string;
  original_filename: string;
  sha256_hash: string;
  mime_type: string;
  status: string;
  duplicate_of: string | null;
  chunks: LineageChunk[];
}

/** Mirrors `_data_quality_report_response` (apps/api risk/interface/router.py). */
export interface DataQualityIssue {
  record_index: number;
  field: string;
  code: string;
  severity: string;
  message: string;
}

export interface DataQualityReport {
  id: string;
  engagement_id: string;
  batch_id: string;
  total_records: number;
  error_count: number;
  warning_count: number;
  is_valid: boolean;
  issues: DataQualityIssue[];
  created_by: string;
  created_at: string;
}

/** Mirrors `_hybrid_search_result_response` (apps/api retrieval/interface/router.py). RRF-fused:
 * `rank` is the fused score; `keyword_rank` / `semantic_rank` are the 1-based positions in each
 * leg, null when the chunk was absent from that leg. */
export interface HybridSearchResult {
  chunk_id: string;
  document_id: string;
  text: string;
  rank: number;
  keyword_rank: number | null;
  semantic_rank: number | null;
  fused_score: number;
}

/** Mirrors `_embedding_job_response` (retrieval/interface/router.py). */
export type EmbeddingJobStatus = "pending" | "running" | "succeeded" | "failed";

export interface EmbeddingJob {
  job_id: string;
  document_id: string;
  status: EmbeddingJobStatus;
  embedded_count: number;
  error: string | null;
  created_at: string | null;
  finished_at: string | null;
}

/** Mirrors `PromptVersionResponse` (agent-orchestrator interface/schemas.py). Prompt versions are
 * global-by-role — they carry no engagement_id. */
export type PromptVersionStatus = "draft" | "active" | "archived";

export interface PromptVersion {
  id: string;
  role: string;
  version: number;
  content: string;
  model_alias: string;
  status: PromptVersionStatus;
  created_by: string | null;
  created_at: string | null;
  promoted_at: string | null;
}

/** Mirrors `EvalRunResponse` (agent-orchestrator interface/schemas.py). `aggregate` is the
 * run-level summary JSONB: mean_coverage, unknown_citation_count, judge_available, cases. */
export interface EvalCaseResult {
  case_index: number;
  passed: boolean;
  coverage: number;
  unknown_citations: string[];
  unused_passages: string[];
  judge_score: number | null;
}

export interface EvalRun {
  id: string;
  engagement_id: string;
  status: string;
  case_count: number;
  pass_count: number;
  aggregate: Record<string, unknown>;
  judge_available: boolean;
  results: EvalCaseResult[];
  created_by: string | null;
  created_at: string | null;
}

/** Mirrors `GuardrailTestResponse` (agent-orchestrator interface/schemas.py). `blocked` is true
 * exactly when an injection pattern hits; PII is reported and redacted, never a block. */
export interface GuardrailTestResult {
  blocked: boolean;
  redacted_text: string;
  pii_hits: Record<string, string>[];
  injection_hits: Record<string, string>[];
}

/* ------------------------------------------------------------------ */
/* Phase 4 — model registry, drift/calibration, configurable dashboards */
/* ------------------------------------------------------------------ */

/** Mirrors `_model_version_response` (apps/api risk/interface/router.py). */
export interface ModelVersion {
  id: string;
  version: string;
  weights: Record<string, number>;
  is_active: boolean;
  is_archived: boolean;
  notes: string | null;
  created_by: string | null;
  created_at: string;
}

export interface DriftBucket {
  bucket: string;
  expected_share: number;
  actual_share: number;
  psi_contribution: number;
}

export interface ModelDrift {
  older_version: string | null;
  newer_version: string | null;
  older_count: number;
  newer_count: number;
  older_mean: number | null;
  newer_mean: number | null;
  psi: number | null;
  buckets: DriftBucket[];
}

export interface CalibrationBucket {
  bucket: string;
  transaction_count: number;
  flagged_count: number;
  confirmed_rate: number | null;
}

export interface ModelCalibration {
  score_version: string | null;
  buckets: CalibrationBucket[];
}

export type DashboardWidgetType = "heatmap" | "vendor_network" | "trends" | "top_findings";

export interface DashboardWidget {
  type: DashboardWidgetType;
  title: string;
}

/** Mirrors `_dashboard_response` (apps/api dashboards/interface/router.py). */
export interface DashboardConfig {
  id: string;
  engagement_id: string;
  name: string;
  widgets: DashboardWidget[];
  is_shared: boolean;
  share_token: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string;
}

export interface HeatmapCell {
  anomaly_type: string;
  severity: string;
  count: number;
}

export interface VendorNode {
  name: string;
  transaction_count: number;
  anomaly_count: number;
}

export interface VendorEdge {
  source: string;
  target: string;
  shared_entity_id: string;
}

export interface TrendPoint {
  month: string;
  transaction_count: number;
  anomaly_count: number;
  mean_risk_score: number | null;
}

export interface TopFinding {
  id: string;
  title: string;
  severity: string;
  status: string;
}

export interface DashboardData {
  heatmap: HeatmapCell[] | null;
  vendor_network_nodes: VendorNode[] | null;
  vendor_network_edges: VendorEdge[] | null;
  trends: TrendPoint[] | null;
  top_findings: TopFinding[] | null;
}

/* ------------------------------------------------------------------ */
/* Phase 5 — governance: audit trail, report approvals, membership    */
/* ------------------------------------------------------------------ */

/** Mirrors `_audit_event_response` (apps/api audit_trail/interface/router.py). */
export interface AuditEvent {
  id: string;
  engagement_id: string;
  actor_type: string;
  actor_id: string;
  action: string;
  subject_type: string;
  subject_id: string;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  occurred_at: string;
  /** Hash chain (Wave 3): null for legacy rows written before chaining existed. */
  prev_hash: string | null;
  entry_hash: string | null;
}

/* ------------------------------------------------------------------ */
/* Wave 3 — rule catalog, ML explanations, feedback loop, graph tests, */
/* hash-chained audit trail                                            */
/* ------------------------------------------------------------------ */

/** One rule in the catalog, merged with its measured performance. Mirrors `rule_catalog_dicts`
 * + the measured fields `RiskService.rule_catalog` adds. Precision/recall are null when the rule
 * is not measurable on the sample data — never 0.00. */
export interface RuleCatalogEntry {
  rule: string;
  name: string;
  definition: string;
  threshold: string;
  population: string;
  expected_false_positive_rate: string;
  measurable: boolean;
  reliability_note: string;
  measured_precision: number | null;
  measured_recall: number | null;
  measured_flagged_external_ids: string[];
  measured: boolean;
}

export interface RuleCatalog {
  engagement_id: string;
  transaction_count: number;
  labels_available: boolean;
  roster_available: boolean;
  rules: RuleCatalogEntry[];
  benford: {
    fired: boolean;
    mad: number | null;
    sample_size: number;
    notes: string;
    reliability: string;
  };
}

/** One contributing feature behind an ML flag, in plain English. */
export interface MlFeatureReason {
  rank: number;
  feature: string;
  text: string;
  evidence: Record<string, unknown>;
}

export interface MlExplanation {
  score_id: string;
  engagement_id: string;
  subject_type: string;
  subject_id: string;
  score: string;
  score_version: string;
  reasons: MlFeatureReason[];
  computed_at: string;
}

/** One rule's disposition counts from the feedback loop. */
export interface FeedbackEntry {
  rule: string;
  total: number;
  confirmed: number;
  dismissed: number;
  still_open: number;
  decided: number;
  false_positive_rate: number | null;
}

/** One threshold suggestion — a proposal only; thresholds never auto-adjust. */
export interface ThresholdSuggestion {
  rule: string;
  parameter: string;
  current_value: number;
  suggested_value: number | null;
  rationale: string;
  basis: string;
  status: string;
}

export interface FeedbackSummary {
  engagement_id: string;
  feedback: FeedbackEntry[];
  suggestions: ThresholdSuggestion[];
}

/** One approved threshold override in the rule-config store. */
export interface RuleConfig {
  rule: string;
  config: Record<string, number>;
  updated_by: string | null;
  updated_at: string;
}

/** One pre-built graph test's static metadata. */
export interface GraphTestDefinition {
  test_id: string;
  name: string;
  description: string;
}

/** One citable graph-test exception — the graph path is the citation. */
export interface GraphTestException {
  test_id: string;
  vendor_id: string;
  vendor_name: string;
  path: string;
  severity: string;
  evidence: Record<string, unknown>;
  finding_id: string | null;
}

export interface GraphTestResult {
  test_id: string;
  name: string;
  description: string;
  verdict: "exception" | "no_exception" | "no_data";
  graph_source: "neo4j" | "postgres-fallback";
  evaluated_vendor_count: number;
  notes: string;
  exceptions: GraphTestException[];
}

/** The result of re-computing one engagement's audit-trail hash chain. */
export interface ChainVerification {
  engagement_id: string;
  intact: boolean;
  checked: number;
  legacy_unhashed: number;
  retention_truncated: number;
  first_broken_event_id: string | null;
  first_broken_reason: string | null;
}

/** The engagement's audit-trail retention setting (default 7 years). */
export interface RetentionSetting {
  engagement_id: string;
  retain_years: number;
  is_default: boolean;
  updated_by: string | null;
  updated_at: string | null;
}

/* ------------------------------------------------------- Phase 7: ETL */

export interface EtlDqCheck {
  name: string;
  sql: string;
  operator: string;
  threshold: number;
}

export interface EtlStage {
  name: string;
  kind: string;
  sql_key: string;
  target_table: string;
  dq_checks: EtlDqCheck[];
}

export interface EtlPipeline {
  id: string;
  engagement_id: string;
  key: string;
  name: string;
  description: string;
  schedule_cron: string | null;
  next_run_at: string | null;
  stages: EtlStage[];
  source_dataset_keys: string[];
  target_dataset_keys: string[];
  is_active: boolean;
  created_by: string | null;
  created_at: string | null;
}

export interface EtlStageResult {
  stage_name: string;
  target_table: string;
  status: "succeeded" | "failed" | "skipped";
  row_count: number | null;
  duration_ms: number;
  error: string | null;
  sample_rows: Record<string, unknown>[];
}

export interface EtlDqResult {
  check_name: string;
  stage_name: string;
  passed: boolean;
  actual: number | null;
  threshold: number;
  operator: string;
  error: string | null;
}

export interface EtlRun {
  id: string;
  pipeline_id: string;
  engagement_id: string;
  status: "pending" | "running" | "succeeded" | "failed";
  engine: "pyspark-local" | "sqlite-compat";
  stage_results: EtlStageResult[];
  dq_results: EtlDqResult[];
  error: string | null;
  triggered_by: string | null;
  duration_ms: number | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface EtlLineageEdge {
  id: string;
  pipeline_id: string;
  run_id: string;
  source_dataset_key: string;
  target_dataset_key: string;
  label: string;
  count: number;
  created_at: string | null;
}

/* ------------------------------------------------- Phase 7: gold marts */

export interface GoldMarts {
  engagement_id: string;
  generated_at: string;
  findings_by_severity: { severity: string; finding_count: number }[];
  risk_by_vendor: {
    vendor: string;
    txn_count: number;
    mean_amount: number | null;
    max_amount: number | null;
  }[];
  trends: { month: string; transaction_count: number; anomaly_count: number; mean_risk_score: number | null }[];
  top_findings: { id: string; title: string; severity: string; status: string }[];
}

/* ------------------------------------------------- Phase 7: ML / serving */

export interface ExperimentRun {
  id: string;
  engagement_id: string;
  name: string;
  model_name: string;
  model_version_id: string | null;
  params: Record<string, unknown>;
  metrics: Record<string, number>;
  status: "running" | "completed" | "failed";
  created_by: string | null;
  created_at: string;
  updated_at: string | null;
}

export interface ModelEndpoint {
  id: string;
  engagement_id: string;
  name: string;
  model_version_id: string;
  status: "creating" | "active" | "inactive" | "failed";
  url: string | null;
  created_by: string | null;
  created_at: string;
  updated_at: string | null;
}

export interface SignalContribution {
  signal: string;
  value: number;
  weight: number;
  weighted_contribution: number;
}

export interface RiskScoreExplanation {
  score_id: string;
  engagement_id: string;
  subject_type: string;
  subject_id: string;
  score: number;
  score_version: string;
  final_score: number;
  contributions: SignalContribution[];
  computed_at: string;
  note: string;
}

/* ------------------------------------------------- Phase 7: agentic AI */

export interface AgentRoleDef {
  role: string;
  name: string;
  description: string;
  calls_llm: boolean;
  tools: string[];
  prompt_key: string;
}

export interface AgentRunSummary {
  id: string;
  engagement_id: string;
  use_case: string;
  status: string;
  initiated_by: string;
  task: string;
  created_at: string | null;
}

export interface RunStep {
  id: string;
  run_id: string;
  engagement_id: string;
  sequence: number;
  node_name: string;
  status: string;
  started_at: string | null;
  finished_at: string | null;
  duration_ms: number | null;
  output_keys: string[];
  error: string | null;
}

export interface KillSwitchState {
  active: boolean;
  changed_by: string | null;
  reason: string | null;
  changed_at: string | null;
  /** Runs the engage force-killed mid-flight (empty when none were). */
  killed_run_ids?: string[];
}

/** Mirrors `ChunkDetail` (apps/api retrieval router): one cited chunk with its audit-unit
 * provenance — which invoice/clause/statement line it is, and its page/line offsets. */
export interface ChunkDetail {
  chunk_id: string;
  document_id: string;
  engagement_id: string;
  text: string;
  char_start: number | null;
  char_end: number | null;
  unit_type: string | null;
  unit_ref: string | null;
  page_number: number | null;
  line_start: number | null;
  line_end: number | null;
}

/** Mirrors the persisted retrieval trace (apps/api retrieval router): one query's full
 * fusion record, so a reviewer can re-perform the search. */
export interface RetrievalTrace {
  trace_id: string;
  engagement_id: string;
  query: string;
  top_k: number;
  rerank: boolean;
  reranker: string | null;
  keyword: { chunk_id: string; score: number }[];
  semantic: { chunk_id: string; score: number }[];
  fused: { chunk_id: string; score: number }[];
  reranked: { chunk_id: string; score: number }[];
  created_by: string | null;
  created_at: string | null;
}

/** One standing Q&A case (agent-orchestrator `standing_cases.json`) — the test set itself is
 * customer-visible, so the UI lists it next to the numbers it produces. */
export interface StandingCase {
  case_id: string;
  query: string;
  query_type: string;
  description: string;
  expected_fragments: string[];
  expected_answer_fragments: string[];
}

/** One standing-eval run (agent-orchestrator `StandingEvalRunResponse`): the Q&A outcome per
 * case and per query type plus the embedded rule-engine numbers. */
export interface StandingEvalRun {
  id: string;
  engagement_id: string;
  status: string;
  case_count: number;
  pass_count: number;
  top_k: number;
  answer_available: boolean;
  // Wave 1 per-model evaluation: the alias the set ran under, the mode (champion /
  // shadow / canary), and the standing metrics. Null = not measured on this run.
  model_alias: string | null;
  eval_mode: string;
  citation_precision: number | null;
  citation_recall: number | null;
  abstention_rate: number | null;
  cost_per_task_usd: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  by_query_type: Record<
    string,
    { case_count: number; retrieval_recall: number; mean_citation_accuracy: number | null; pass_count: number }
  >;
  rule_metrics: Record<string, unknown> | null;
  cases: Record<string, unknown>[];
  created_by: string | null;
  created_at: string | null;
}

/** One engagement's AI settings (agent-orchestrator `AiConfigResponse`). */
export interface AiConfig {
  engagement_id: string;
  model_primary: string;
  model_fast: string;
  top_k: number;
  guardrail_strictness: string;
  temperature: number;
  daily_budget_usd: number | null;
  eval_pending: boolean;
  last_eval_run_id: string | null;
  // Wave 1 per-task model aliases (null = the task's default) and data residency
  // ('standard' = global routing, 'au-only' = AU deployments only).
  model_rag: string | null;
  model_orchestration: string | null;
  model_classification: string | null;
  model_adjudication: string | null;
  model_report: string | null;
  data_residency: string;
  updated_at: string | null;
}

/** One row of the per-model eval summary (agent-orchestrator `ModelEvalSummaryResponse`):
 * the A/B comparison — one row per model alias the engagement has eval runs for. */
export interface ModelEvalSummary {
  model_alias: string;
  run_count: number;
  pass_rate: number;
  citation_precision: number | null;
  citation_recall: number | null;
  abstention_rate: number | null;
  mean_citation_coverage: number | null;
  mean_cost_per_task_usd: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
  last_run_at: string | null;
}

/** One LLM model version in the governed registry (agent-orchestrator
 * `LlmModelVersionResponse`). Production callers load the alias, never a version. */
export interface LlmModelVersion {
  id: string;
  alias: string;
  vendor_model_id: string;
  provider: string;
  status: "dev" | "staging" | "prod" | "archived";
  alias_role: "champion" | "challenger";
  traffic_share: number;
  prompt_version_id: string | null;
  eval_scores: Record<string, number> | null;
  eval_run_id: string | null;
  approver: string | null;
  deployed_at: string | null;
  rollback_target_id: string | null;
  residency: string;
  index_pricing: { input_usd_per_million: number; output_usd_per_million: number } | null;
  pricing_source: string | null;
  notes: string | null;
  gateway_match: boolean | null;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

/** Run provenance (agent-orchestrator `RunProvenanceResponse`): everything about how one agent
 * run was produced. */
export interface RunProvenance {
  run_id: string;
  engagement_id: string;
  use_case: string;
  status: string;
  task: string;
  initiated_by: string;
  created_at: string | null;
  steps: RunStep[];
  prompt_versions_used: Record<string, string>;
  active_prompt_versions: Record<string, Record<string, unknown>>;
  guardrail_flags: Record<string, unknown>[];
  hitl_decisions: {
    id: string;
    run_id: string;
    engagement_id: string;
    step_name: string;
    decision: string | null;
    reviewer_id: string | null;
    reason: string | null;
    created_at: string | null;
    resolved_at: string | null;
  }[];
  evaluation_score: number | null;
  ai_config_at_run_time: Record<string, unknown> | null;
  current_ai_config: Record<string, unknown>;
  usage_since_run_start: {
    models: {
      model_alias: string;
      calls: number;
      prompt_tokens: number;
      completion_tokens: number;
      total_tokens: number;
      mean_latency_ms: number | null;
      p95_latency_ms: number | null;
      cost_usd: number | null;
      // Wave 1: how many of this model's calls were served by a fallback.
      fallback_calls: number;
    }[];
    total_calls: number;
    total_tokens: number;
    total_cost_usd: number | null;
  };
  latest_standing_eval: Record<string, unknown> | null;
}

/** Ray message provenance (agent-orchestrator `RayMessageProvenanceResponse`). */
export interface RayMessageProvenance {
  message_id: string;
  engagement_id: string;
  user_id: string;
  role: string;
  message_type: string;
  content: string;
  created_at: string | null;
  model: string | null;
  router_prompt: string | null;
  guardrail: string | null;
  pii_redacted: boolean;
  run_id: string | null;
  run_status: string | null;
  run_provenance_path: string | null;
}

/** Wave 2: Xero live sync (read-first) + continuous monitoring. */

export interface XeroConnection {
  id: string;
  tenant_id: string;
  tenant_name: string;
  tenant_type: string | null;
  tier: string;
  tier_source: string;
  status: string;
  token_health: string;
  access_token_expires_at: string | null;
  refresh_token_expires_at: string | null;
  period_lock_date: string | null;
  end_of_year_lock_date: string | null;
  is_demo_company: boolean;
  daily_calls_used: number;
  daily_calls_date: string | null;
  last_synced_at: string | null;
}

export interface XeroConnectionState {
  configured: boolean;
  token_cipher_configured: boolean;
  webhook_configured: boolean;
  connected: boolean;
  connection: XeroConnection | null;
  scopes: string[];
  daily_limit: number;
  daily_remaining: number | null;
  live_sync: string;
  journals?: string;
  bank_reconciliation?: string;
  detail?: string;
}

export interface XeroResourceResult {
  resource: string;
  xero_count: number;
  stored_count: number;
  imported_transactions: number;
  skipped_already_imported: number;
  error: string | null;
}

export interface XeroReconciliation {
  per_resource: Record<string, Record<string, unknown>>;
  trial_balance_total_debit: string | null;
  trial_balance_total_credit: string | null;
  trial_balance_balanced: boolean | null;
  is_demo_company: boolean;
  balanced: boolean;
}

export interface XeroSyncRun {
  id: string;
  engagement_id: string;
  connection_id: string;
  trigger: string;
  status: string;
  resource_results: XeroResourceResult[];
  reconciliation: XeroReconciliation | null;
  error: string | null;
  duration_ms: number | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface XeroMonitoringRun {
  id: string;
  engagement_id: string;
  connection_id: string;
  sync_run_id: string | null;
  status: string;
  new_anomaly_ids: string[];
  new_anomaly_count: number;
  cost_of_waiting: Record<string, Record<string, unknown>>;
  cost_of_waiting_basis: string;
  error: string | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface XeroQueueItem {
  anomaly_id: string;
  anomaly_type: string;
  severity: string;
  transaction_id: string | null;
  detected_at: string;
  details: Record<string, unknown>;
  sync_run_id: string | null;
  cost_of_waiting: Record<string, unknown> | null;
}

/** Wave 8 — one ACFE scheme in the benchmarking view, ranked by ACFE case
 *  frequency *overall*. ACFE 2024 does not publish per-industry scheme
 *  rates, so this ranking is the same for every industry — the UI says so. */
export interface AcfeBenchmarkScheme {
  scheme: string;
  label: string;
  case_share_pct: number;
  median_loss_usd: string;
  basis: string;
}

/** Wave 8 — the ACFE benchmarking view for one engagement: the ACFE 2024
 *  benchmark for firms of this size, plus this engagement's open alerts
 *  measured against it. Every derived number carries its basis; ACFE is a
 *  survey of investigated cases, not a population sample — a benchmark,
 *  never a prediction for this client. */
export interface AcfeBenchmark {
  industry: string | null;
  size_band: string;
  size_band_requested: string;
  employee_count: number | null;
  median_loss_usd: string;
  median_loss_basis: string;
  median_months_undetected: number;
  median_monthly_loss_usd: string;
  monthly_loss_basis: string;
  annual_revenue_usd: string | null;
  revenue_at_risk_usd: string | null;
  revenue_at_risk_basis: string | null;
  schemes_ranked: AcfeBenchmarkScheme[];
  schemes_basis: string;
  detection_mix: { method: string; label: string; share_pct: number; basis: string }[];
  caveat: string;
  open_alerts: number;
  open_alerts_by_severity: Record<string, number>;
  total_cost_of_waiting_usd: string;
  max_single_cost_of_waiting_usd: string;
  alerts_with_cost_of_waiting: number;
  cost_of_waiting_basis: string;
  client_vs_acfe_median: string;
}

export interface XeroDigest {
  id: string;
  engagement_id: string;
  week_start: string;
  generated_at: string | null;
  generated_by: string | null;
  items: Record<string, unknown>[];
  total_open: number;
  shown: number;
  overflow_count: number;
  cost_of_waiting_basis: string;
}

export interface XeroJob {
  id: string;
  engagement_id: string;
  connection_id: string | null;
  kind: string;
  interval_hours: number;
  status: string;
  next_run_at: string | null;
  retry_count: number;
  next_attempt_at: string | null;
  last_error: string | null;
  last_run_at: string | null;
}

/** Wave C — one scheduled job as the scheduler view shows it: aggregated
 * across the real job tables (Xero, QuickBooks, MYOB) plus the synthetic
 * retention job. `source` names the table the job lives in (or
 * `retention`); a job appears here only when its row exists — nothing
 * claims to be scheduled when it is not. */
export interface SchedulerJob {
  source: string;
  job_id: string | null;
  engagement_id: string;
  kind: string;
  interval_hours: number;
  status: string;
  next_run_at: string | null;
  retry_count: number;
  next_attempt_at: string | null;
  last_error: string | null;
  last_run_at: string | null;
}

/** Wave C — one recorded outcome of the scheduler entry point: which
 * scheduled job ran, when, what happened, and the error when it failed. */
export interface SchedulerRun {
  id: string;
  kind: string;
  engagement_id: string | null;
  job_id: string | null;
  status: string;
  detail: string | null;
  error: string | null;
  next_run_at: string | null;
  duration_ms: number | null;
  started_at: string | null;
  finished_at: string | null;
}

export interface XeroSetup {
  configured: boolean;
  token_cipher_configured: boolean;
  webhook_configured: boolean;
  redirect_uri: string | null;
  scopes: string[];
  sync_resources: string[];
  limits: Record<string, number>;
  developer_portal_steps: string[];
  notes: string[];
}

/** Wave 3 — PBC client portal with AI prescreen. Mirrors the response
 * builders in `apps/api/src/auditmind_api/pbc/interface/router.py`. */

export interface PbcRequest {
  id: string;
  engagement_id: string;
  period_label: string;
  title: string;
  description: string;
  document_type_expected: string;
  assignee_name: string;
  assignee_email: string;
  due_date: string | null;
  status: string;
  effective_status: string;
  priority: string;
  waived_reason: string | null;
  created_at: string | null;
}

export interface PbcExtractedField {
  field: string;
  value: string;
  source_snippet: string;
  confidence: number;
}

export interface PbcPrescreen {
  id: string;
  upload_id: string;
  request_id: string;
  engagement_id: string;
  verdict: string;
  confidence: number;
  model_alias: string;
  llm_used: boolean;
  extracted_fields: PbcExtractedField[];
  gaps: string[];
  reasoning: string;
  status: string;
  needs_human_review: boolean;
  reviewed_by: string | null;
  reviewed_at: string | null;
  created_at: string | null;
}

export interface PbcUpload {
  id: string;
  request_id: string;
  engagement_id: string;
  filename: string;
  mime_type: string;
  sha256_hash: string;
  version_number: number;
  uploaded_via: string;
  document_id: string | null;
  is_current: boolean;
  created_at: string | null;
}

export interface PbcUploadResult {
  upload: PbcUpload;
  prescreen: PbcPrescreen;
  auto_accepted: boolean;
  note?: string;
}

export interface PbcComment {
  id: string;
  request_id: string;
  author_kind: string;
  author_label: string;
  body: string;
  created_at: string | null;
}

export interface PbcCompleteness {
  engagement_id?: string;
  period_label?: string | null;
  total: number;
  received: number;
  outstanding: number;
  overdue: number;
  waived: number;
  percent_complete: number;
}

export interface PbcTemplateItem {
  title: string;
  document_type_expected: string;
  priority: string;
  due_offset_days: number;
  description: string;
}

export interface PbcTemplate {
  id: string;
  engagement_id: string;
  name: string;
  period_label: string;
  items: PbcTemplateItem[];
  created_at: string | null;
}

export interface PbcMagicLink {
  id: string;
  engagement_id: string;
  assignee_email: string;
  assignee_name: string;
  expires_at: string;
  revoked: boolean;
  last_used_at: string | null;
  token?: string;
  url_path?: string;
}

export interface PbcReminder {
  id: string;
  request_id: string;
  kind: string;
  scheduled_for: string;
  status: string;
  sent_at: string | null;
}

export interface PbcSetup {
  engagement_id: string;
  inbound_email_configured: boolean;
  inbound_email_address: string | null;
  inbound_email_steps: string[];
  prescreen_mode: string;
  prescreen_model_alias: string;
  prescreen_confidence_threshold: number;
  prescreen_llm_steps: string[];
  ingestion_wired: boolean;
  reminder_mail_configured: boolean;
  reminder_mail_steps: string[];
  magic_link_ttl_hours: number;
  client_seats: string;
}

export interface PbcPortalView {
  assignee_email: string;
  assignee_name: string;
  engagement_id: string;
  requests: PbcRequest[];
}

/** Trust Pack (Wave 4) — mirrors the API's trust responses. */

export interface TrustSoc2Control {
  id: string;
  criterion: string;
  control_code: string;
  title: string;
  description: string;
  status: "not_started" | "in_progress" | "implemented";
  evidence: string;
  evidence_link: string;
  notes: string;
  observation_started_at: string | null;
  observation_ends_at: string | null;
  updated_by: string | null;
  updated_at: string | null;
}

export interface TrustTypeIi {
  status: string;
  observation_started_at: string | null;
  observation_ends_at: string | null;
  observation_window_months: string;
  note: string;
}

export interface TrustChecklist {
  controls: TrustSoc2Control[];
  type_ii: TrustTypeIi;
}

/** Type II readiness tracker (Wave E) — mirrors the API's tracker response. */

export type TrustReadinessStepStatus =
  | "not_started"
  | "in_progress"
  | "blocked"
  | "complete";

export interface TrustReadinessStep {
  id: string;
  step_code: string;
  title: string;
  description: string;
  status: TrustReadinessStepStatus;
  owner: string | null;
  started_at: string | null;
  completed_at: string | null;
  evidence_link: string;
  notes: string;
  report_reference: string | null;
  observation_months: number | null;
  updated_by: string | null;
  updated_at: string | null;
}

export interface TrustReadinessTracker {
  steps: TrustReadinessStep[];
  overall_status: string;
  evidence_coverage: {
    total: number;
    implemented: number;
    in_progress: number;
    not_started: number;
  };
  type_ii: {
    status: string;
    report_reference: string | null;
    certified: boolean;
    note: string;
  };
}

export interface TrustSubProcessor {
  id: string;
  provider: string;
  purpose: string;
  data_handled: string;
  trains_on_customer_data: boolean | null;
  retention: string;
  residency: string;
  notes: string;
}

export interface TrustSubProcessors {
  sub_processors: TrustSubProcessor[];
  basis_note: string;
  isolation: { title: string; statement: string };
}

export interface TrustModelCard {
  alias: string;
  vendor_model_id: string;
  provider: string;
  role: string;
  status: string;
  residency: string;
  residency_note: string;
  intended_use: string;
  known_limits: string;
  data_handling: string;
  eval_scores: Record<string, number> | null;
  eval_run_id: string | null;
  index_pricing: Record<string, number> | null;
  pricing_source: string | null;
  pricing_basis: string;
  approver: string | null;
  deployed_at: string | null;
}

export interface TrustEvalReportModelRow {
  model_alias: string;
  run_id: string | null;
  run_at: string | null;
  case_count: number | null;
  pass_count: number | null;
  citation_precision: number | null;
  citation_recall: number | null;
  abstention_rate: number | null;
  canary_cases: number | null;
  false_positive_rate: number | null;
  cost_per_task_usd: number | null;
  latency_p50_ms: number | null;
  latency_p95_ms: number | null;
}

export interface TrustEvalReport {
  id: string;
  engagement_id: string;
  period: string;
  method: string;
  golden_set: string;
  known_limits: string;
  per_model: TrustEvalReportModelRow[];
  published_by: string | null;
  status: string;
  published_at: string | null;
}

export interface TrustReportRequest {
  id: string;
  requester_name: string;
  requester_email: string;
  organisation: string;
  status: string;
  requested_by: string | null;
  notes: string | null;
  requested_at: string | null;
  fulfilled_at: string | null;
}

export interface TrustAutomatedDecision {
  decision: string;
  what_happens: string;
}

export interface TrustAutomatedDecisionsDisclosure {
  title: string;
  effective_from: string;
  law: string;
  summary: string;
  decision_types: TrustAutomatedDecision[];
  personal_information_used: string[];
  human_review: string;
  small_business_note: string;
}

export interface TrustRelianceNote {
  title: string;
  effective_from: string;
  effective_scope: string;
  law: string;
  summary: string;
  can_rely_on: string[];
  cannot_rely_on: string[];
  isa_500_note: string;
}

/* ------------------------------------------------------- Wave 5: transparent reasoning + MCP */

/** One summarised reasoning trace — never raw chain-of-thought verbatim. */
export interface ReasoningTrace {
  id: string;
  engagement_id: string;
  run_id: string | null;
  finding_id: string | null;
  step_name: string;
  effort: "low" | "medium" | "high" | "max";
  model_alias: string | null;
  considered: string[];
  ruled_out: { claim: string; reason: string }[];
  confidence: number;
  what_would_change: string | null;
  summary: string;
  thinking_tokens: number;
  abstained: boolean;
  created_at: string;
}

export type SubagentRole = "explorer" | "reviewer" | "adjudicator" | "challenger";
export type SubagentVerdict = "agree" | "challenge" | "abstain";

export interface SubagentActivity {
  id: string;
  engagement_id: string;
  run_id: string;
  role: SubagentRole;
  model_alias: string;
  task: string;
  summary: string;
  verdict: SubagentVerdict;
  confidence: number;
  challenge_notes: string | null;
  created_at: string;
}

export interface SkillStep {
  title: string;
  instruction: string;
  checks: string[];
}

export interface SkillPack {
  id: string;
  name: string;
  title: string;
  description: string;
  version: number;
  status: "draft" | "active" | "archived";
  steps: SkillStep[];
  expected_evidence: string[];
  created_at: string | null;
}

export interface SkillInvocation {
  id: string;
  skill_name: string;
  skill_version: number;
  run_id: string;
  engagement_id: string;
  invoked_by: string;
  invoked_at: string;
}

export interface McpServerSummary {
  name: string;
  description: string;
  tools: string[];
}

export interface McpToolSummary {
  name: string;
  server_name: string;
  description: string;
  input_schema: Record<string, unknown>;
  requires_approval: boolean;
}

export interface ExternalMcpServer {
  id: string;
  name: string;
  url: string;
  status: "active" | "disabled";
  added_by: string;
  added_at: string;
}

export interface McpCallLogEntry {
  id: string;
  server_name: string;
  tool_name: string;
  engagement_id: string | null;
  caller_id: string;
  status: "succeeded" | "failed" | "refused";
  duration_ms: number;
  arguments: Record<string, unknown>;
  result_summary: string | null;
  error: string | null;
  created_at: string | null;
}

export interface ConstitutionPublication {
  id: string;
  version: number;
  title: string;
  content: string;
  principles: string[];
  enforced_by: string[];
  published_at: string | null;
}

/** Wave 6 governed catalog (apps/api catalog/governed). */

export type GovernedAssetType =
  | "document"
  | "table"
  | "model"
  | "prompt"
  | "finding"
  | "report"
  | "skill"
  | "eval_run"
  | "job_run"
  | "ask_answer";

export interface GovernedAsset {
  id: string;
  engagement_id: string;
  asset_type: GovernedAssetType;
  name: string;
  source_table: string | null;
  source_id: string | null;
  owner: string | null;
  description: string | null;
  read_roles: string[];
  write_roles: string[];
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
  latest_version_no: number | null;
}

export interface GovernedAssetVersion {
  id: string;
  asset_id: string;
  version_no: number;
  snapshot: Record<string, unknown>;
  content_hash: string;
  prev_hash: string;
  entry_hash: string;
  supersedes_version_id: string | null;
  note: string | null;
  created_by: string | null;
  created_at: string | null;
}

export interface GovernedAssetLineage {
  asset: GovernedAsset;
  ancestors: GovernedAsset[];
  descendants: GovernedAsset[];
  edges: {
    id: string;
    parent_asset_id: string;
    child_asset_id: string;
    relation: string;
  }[];
}

export interface TimeTravelSnapshot {
  engagement_id: string;
  as_of: string;
  assets: {
    asset_id: string;
    asset_type: string;
    name: string;
    version_no: number;
    snapshot: Record<string, unknown>;
    version_created_at: string | null;
  }[];
  counts_by_type: Record<string, number>;
  chain_intact: boolean;
}

export interface PromotionGateCheck {
  threshold: number;
  measured: number | null;
  passed: boolean;
  reason?: string;
  skipped?: boolean;
}

export interface PromotionGate {
  passed: boolean;
  checks: Record<string, PromotionGateCheck>;
}

export interface RegistryModel {
  id: string;
  kind: "llm" | "ensemble";
  alias: string;
  vendor_model_id: string | null;
  provider: string | null;
  status: string;
  alias_role: string;
  traffic_share: number;
  eval_scores: Record<string, unknown>;
  approver: string | null;
  deployed_at: string | null;
  rollback_target_id: string | null;
  residency: string | null;
  eval_run_count: number;
  promotion_gate: PromotionGate;
}

export interface RegistryPrompt {
  id: string;
  role: string;
  version: number;
  model_alias: string;
  status: string;
  created_by: string | null;
  created_at: string | null;
  promoted_at: string | null;
}

export interface GatewayEvent {
  id: string;
  user_id: string;
  model_alias: string;
  prompt_tokens: number;
  completion_tokens: number;
  latency_ms: number;
  cost_usd: number | null;
  fallback_used: boolean;
  fallback_model: string | null;
  created_at: string | null;
}

export interface GatewaySpend {
  engagement_id: string;
  window_hours: number;
  total_cost_usd: number | null;
  priced_call_count: number;
  unpriced_call_count: number;
  fallback_call_count: number;
  daily_budget_usd: number | null;
  by_model: {
    model_alias: string;
    calls: number;
    cost_usd: number | null;
    unpriced_calls?: number;
    fallback_calls?: number;
  }[];
}

export type ScheduledJobKind = "ingestion" | "xero_sync" | "monitoring" | "eval";

export interface ScheduledJob {
  id: string;
  engagement_id: string;
  name: string;
  kind: ScheduledJobKind;
  schedule: string;
  enabled: boolean;
  created_by: string | null;
  created_at: string | null;
  updated_at: string | null;
}

export interface JobRunHistoryEntry {
  id: string;
  source: "catalog" | "xero_sync" | "monitoring";
  job_id: string | null;
  kind: string;
  status: string;
  attempt: number;
  duration_ms: number | null;
  error: string | null;
  alert_sent: boolean;
  started_at: string | null;
  new_anomalies?: number;
}

export interface AskTemplate {
  key: string;
  name: string;
  description: string;
  keywords: string[];
}

export interface AskAnswer {
  question: string;
  routed: boolean;
  template_key: string | null;
  template_name: string | null;
  sql: string | null;
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  verbalisation: string;
  verbaliser_alias: string;
  model_verbalised: boolean;
  citations: Record<string, unknown>[];
  asset_id: string | null;
}
