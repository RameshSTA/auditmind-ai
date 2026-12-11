# Checkpoint RLS decision (Phase 0, Dec 2026)

## Decision

**No RLS on the `agent_checkpoints` schema. Isolation there rests on two
things: unguessable `thread_id` (the run UUID) and the engagement-membership
re-check on every start/resume route.** This is an explicit, documented
decision — not an oversight, and not a gap left silently.

## Why RLS is not added

1. **The tables do not exist at migration time.** The checkpointer's tables
   (`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`,
   `checkpoint_migrations`) are created and owned by
   `AsyncPostgresSaver.setup()` itself, at service startup — migration
   `d3a70004de04` deliberately does *not* create them. A migration that ran
   `ALTER TABLE agent_checkpoints.checkpoints ENABLE ROW LEVEL SECURITY`
   would fail: there is no such table when migrations run.
2. **The checkpointer writes through its own `psycopg` connection**, outside
   SQLAlchemy and outside the `app.current_user_id` session variable every
   RLS policy in this codebase reads. Even if the tables existed, the policy's
   membership subquery would see no user context on that connection and
   would deny every write — RLS would break checkpointing, not protect it.
3. **No API reads checkpoint rows directly.** The only reader is the
   checkpointer itself, driven by the orchestrator, and the orchestrator only
   ever loads a checkpoint for a `thread_id` that came from a run row the
   caller was already authorized for (membership re-checked in
   `require_engagement_member` on `POST /v1/engagements/{id}/runs` and on
   every HITL resolve). A caller cannot name another engagement's run id:
   the run row lookup is itself RLS-filtered, and a missing run 404s before
   any checkpoint is touched.

## What would change this decision

If LangGraph ever exposes a hook to run its checkpointer DDL through the
application's own SQLAlchemy session (so `app.current_user_id` is set and
the tables exist at migration time), add the standard
engagement-member-only policy on `agent_checkpoints.checkpoints` keyed to a
denormalized `engagement_id` — the checkpointer would need a column for it
first, which it does not have today. Until then, adding a policy is not
possible, and pretending otherwise would be the dishonest option.

## Residual risk, stated plainly

A bug that let a caller supply an arbitrary `thread_id` to the checkpointer
directly would read another run's state. That path does not exist in the
codebase: `thread_id` is always the run id created server-side in
`OrchestrationService.start_run`, never caller-supplied. The defence is
therefore code review of the two routes that touch checkpoints, plus the
integration test that proves a non-member cannot start or resume a run.
