# Experimental features flag

Low-value areas are hidden by default. The code stays, nothing is deleted, but the routes
answer 404 and the web screen shows a notice until the flag is on.

| Service | Setting | Environment variable |
|---|---|---|
| API | `experimental_features_enabled` | `AUDITMIND_EXPERIMENTAL_FEATURES_ENABLED=true` |
| Agent orchestrator | `experimental_features_enabled` | `AGENT_EXPERIMENTAL_FEATURES_ENABLED=true` |
| Web (models screen) | n/a | `AUDITMIND_EXPERIMENTAL_FEATURES=1` |

## What is hidden

API (`risk` router, 15 routes): model-version registry (list, create, promote, archive),
scoring playground, experiment tracking (create, list, get, metrics, complete), serving
endpoints (create, list, get, status, delete). Model validation, drift and calibration stay
on, because they feed the risk scores.

Agent orchestrator (13 routes): skill packs (list, get, create, promote, rollback, invoke,
per-run list), hooks (test, events), reasoning compaction (compact, compactions) and
subagents (run, list). Constitution, reasoning traces and finding challenges stay on.

## Notes

- Hidden routes still appear in the OpenAPI schema, they just return 404. The check is a
  FastAPI dependency (`require_experimental_features`), so it is easy to find and remove.
- Scoring still reads the model registry internally. Only the HTTP surface is hidden.
- Tests that exercise these routes override the dependency (see
  `services/agent-orchestrator/tests/unit/test_wave5_routes.py`).
- The web navigation entry for Models is still visible. The screen explains why it is off.
