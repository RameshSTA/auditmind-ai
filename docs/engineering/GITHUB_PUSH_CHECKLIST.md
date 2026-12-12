# GitHub push checklist — AuditMind AI

Date: 3 Dec 2026. **Do not push from the Linux environment that built this work — there are no
GitHub credentials there and GitHub is unreachable from it** (`git ls-remote` timed out on
3 Dec 2026). Push from the Mac with your own GitHub login, after syncing this HEAD to it.

## 1. What is unpushed

Verified from git on 3 Dec 2026 (not guessed):

| Measure | Verified at `8621e57` (Wave E code complete) | Including this checklist commit |
| --- | --- | --- |
| Unpushed commits since the pushed commit | **136** | **137** |
| Files changed in that range | **888** | **890** |
| Lines changed | +136,342 / −1,886 | +136,342 / −1,886 plus this file and the Wave E doc |

The range is `91422ba..HEAD`. `91422ba` ("Google AI UI rebuild, data and AI engineering core,
README and walkthrough") is the local commit that was pushed to GitHub as `51c5608` — see
§2 for why the SHAs differ.

Re-verify at push time (numbers move if more commits land):

```bash
cd ~/Desktop/auditmind-ai
git log --oneline 91422ba..HEAD | wc -l          # expect 137 after this checklist commit
git diff --name-only 91422ba..HEAD | wc -l       # expect 890
git diff --shortstat 91422ba..HEAD
git log --format="%an <%ae>" 91422ba..HEAD | sort -u   # expect only: Ramesh Shrestha <shrestha.ramesh000@gmail.com>
```

## 2. The diverged-SHA situation (read this before pushing)

The remote tip is `51c5608a1786180bcff572052359da6da2bf5986` on `main`. That commit object is
**not in local history** (verified: `git cat-file -t 51c5608a1786180bcff572052359da6da2bf5986`
fails here). The local `origin/main` ref is even older — `abb78a3`, from the 28 Nov clone, never
fetched since. So `git log origin/main..HEAD` locally reports 134 commits, which **overstates**
the push: it counts commits that are already on GitHub under the re-created SHA.

What happened: the 29 Nov push went through a snapshot mechanism, not plain git. It re-created
the local commit `91422ba` as a new commit `51c5608` on GitHub — same content, different SHA.
Nothing after `91422ba` has ever been pushed. Because the remote tip is not an ancestor of
local `HEAD`, a plain `git push` will be rejected as non-fast-forward. That is expected, not a
sign that something is wrong.

Exact steps:

```bash
cd ~/Desktop/auditmind-ai
git fetch origin
git log --oneline origin/main -3        # expect the tip to be 51c5608a1786180bcff572052359da6da2bf5986
git log --oneline origin/main..HEAD | wc -l   # expect 137 (see §1)

# Prove the divergence is SHA-only: the remote tip's tree must equal 91422ba's tree.
git diff 51c5608 91422ba --stat          # expect EMPTY output — same content, different SHA
git diff 51c5608 91422ba --name-only | wc -l   # expect 0
```

Only if that diff is empty:

```bash
# --force-with-lease, never plain --force: it refuses if anyone else moved origin/main
# since your fetch. It replaces exactly one tip commit (51c5608) with its identical-content
# twin (91422ba) plus the 137 commits after it. No other history is rewritten.
git push --force-with-lease origin main
```

If the diff is **not** empty, stop: the remote tip is not the twin of `91422ba`, and
force-pushing would discard real remote content. Do not push; work out what differs first.

Then verify the push landed:

```bash
git fetch origin
git log origin/main..HEAD --oneline | wc -l   # expect 0
git rev-parse origin/main                      # expect your local HEAD
git ls-remote origin HEAD
```

## 3. The 2 walkthrough MP4s still missing from GitHub

| File | Size (bytes) | In local git? | On GitHub? |
| --- | --- | --- | --- |
| `assets/demo-walkthrough.mp4` | 770,350 | Yes — committed in `91422ba`, still in `HEAD` | **No** |
| `assets/demo-walkthrough-new-design.mp4` | 633,830 | Yes — committed in `91422ba`, still in `HEAD` | **No** |

Why they are missing: the 29 Nov push was a snapshot push that carried **text files only**
(120 text files) and excluded binaries — the MP4s were never in that transfer. They are real
commits in local git (added in `91422ba`, not gitignored, no `.gitattributes` / Git LFS
involved, both well under GitHub's 100 MB file limit), so a normal `git push` from a clone
containing these commits **will** transfer them. The retry to upload them through the browser
failed because the saved GitHub login was rejected as an incorrect username or password —
**the correct password still needs to be entered**; that is the only thing blocking the
browser route, and it is not needed if you push with git.

Verify after the push:

```bash
git ls-tree -r origin/main --name-only | grep '\.mp4$'
# expect both files listed; also check their sizes in the GitHub web UI.
```

If either MP4 is still missing after the push (for example if the push was made from a fresh
clone that does not contain them), add it from the machine that has it:

```bash
git log --oneline -- assets/demo-walkthrough.mp4   # shows which commit carries it
# copy the file from this repo / the Mac, commit it, and push normally.
```

## 4. Pre-push checklist

Run these in order. Do not push until every box is ticked.

- [ ] **On the right machine, at the right HEAD.** The machine you push from has this HEAD
      (Wave E complete, this checklist included). If pushing from the Mac, sync this repo's
      HEAD to `~/Desktop/auditmind-ai` first — the Mac was last synced at `c72f8fb` (3 Dec),
      before Waves A–E. Verify with `git rev-parse HEAD` and `git status` (clean tree).
- [ ] **Tests green.** Verified here on 3 Dec 2026 (Docker not installed, so unit tests only;
      live/integration proof is still owed — see §5):
      - API unit: **966 passed, 2 skipped** (`make test-unit` / `pytest tests/unit -q`)
      - Web: **155 passed** (`npx vitest run`), `tsc --noEmit` clean, `next build` clean
      - Agent orchestrator: **442 passed** (unchanged by Wave E — re-run `make agent-check`
        on the Mac if you want a fresh confirmation)
      - `make check` (ruff + import-linter + mypy + unit tests) green
- [ ] **No secrets in the diff.** Verified here on 3 Dec 2026 with:
      ```bash
      git ls-files | grep -iE '\.(env|pem|key)$'   # expect 0
      git grep -n -iE 'ghp_[A-Za-z0-9]{20,}|github_pat_|sk-[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}' HEAD -- .   # expect nothing
      git grep -n 'BEGIN .*PRIVATE KEY' HEAD -- .   # expect only the two dev-key hits below
      ```
      Results: 0 tracked `.env`/`.pem`/`.key` files, 0 tokens. The only `PRIVATE KEY` hits
      are **two copies of one intentional throwaway dev signing key** —
      `apps/web/src/server/dev-auth.ts` and `scripts/seed_sample_data.py` — documented in
      the file header as committed on purpose for local dev only, loaded only when
      `AUDITMIND_DEV_AUTH=1` **and** `NODE_ENV=development`, and useless in any real
      deployment (the API points at Entra's real JWKS there). Confirm `AUDITMIND_DEV_AUTH`
      is unset in any deployed environment. No real credential, token or password was
      found in the diff.
- [ ] **No mention of the assistant in commits.** Verified: `git log --format=%B
      91422ba..HEAD | grep -ci muse` → **0**, and `git diff 91422ba..HEAD | grep -ci muse`
      → **0**. All 137 commits are authored only by
      `Ramesh Shrestha <shrestha.ramesh000@gmail.com>` (verify with the command in §1).
      No `Co-Authored-By` lines.
- [ ] **Remote state verified first.** §2's fetch + `git diff 51c5608 91422ba` check done,
      diff empty.
- [ ] **Push with `--force-with-lease`** (§2), never plain `--force`.
- [ ] **MP4s verified on GitHub after the push** (§3).

## 5. What is still NOT proven (do not claim otherwise)

- **Live runs.** Docker is not installed in the build environment, so `make dev`, live
  migrations (including Wave E's `fe100001ce01`), live Postgres/Neo4j and live LLM calls
  were never run here. On the Mac: `make dev`, `make migrate`, then prove the Trust Centre
  tracker end to end (see `docs/engineering/soc2-type-ii-readiness-wave-e.md` §7).
- **Integration tests.** API integration tests skip without a database here; run
  `make test-integration` on the Mac.
- **SOC 2 itself.** Nothing in this push claims SOC 2 Type II. The tracker starts at
  `not_started` and the Trust Centre reads "not certified — no report exists yet".
