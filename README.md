<p align="center">
  <img src="docs/assets/banner.svg" alt="DataRescue: when dashboard numbers go quietly wrong, find out why and fix it safely" width="100%">
</p>

<p align="center">
  <img alt="Tests" src="https://img.shields.io/badge/tests-98%20passing-2EA44F">
  <img alt="Root-cause accuracy" src="https://img.shields.io/badge/root%20cause-89%25-2EA44F">
  <img alt="Unsafe applies" src="https://img.shields.io/badge/unsafe%20applies-0-2EA44F">
  <img alt="USC CSCI 599" src="https://img.shields.io/badge/USC-CSCI%20599%20Agentic%20AI-990000">
  <br>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="LangGraph" src="https://img.shields.io/badge/LangGraph-coordinator-1C3C3C">
  <img alt="A2A" src="https://img.shields.io/badge/A2A-JSON--RPC%20agents-6E40C9">
  <img alt="NVIDIA NIM" src="https://img.shields.io/badge/NVIDIA%20NIM-Nemotron-76B900?logo=nvidia&logoColor=white">
  <img alt="DuckDB" src="https://img.shields.io/badge/DuckDB-warehouse-FFF000?logo=duckdb&logoColor=black">
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-console-009688?logo=fastapi&logoColor=white">
  <img alt="Docker" src="https://img.shields.io/badge/Docker-compose-2496ED?logo=docker&logoColor=white">
</p>

<p align="center">
  <b>An agent team that finds, fixes and proves fixes for silent data corruption in analytics pipelines,<br>
  with a human approving every change.</b>
</p>

<p align="center"><a href="docs/demo/DataRescue_demo.mp4"><img src="docs/assets/console.jpg" alt="The DataRescue console: diagnosis with hypotheses and verified evidence, repair attempts, and the approval step" width="88%"></a><br>
<sub><a href="docs/demo/DataRescue_demo.mp4">Watch the 7-minute demo video</a> · <a href="docs/DataRescue_presentation.pdf">Slides (PDF)</a> · <a href="EVAL_REPORT.md">Evaluation report</a></sub></p>

---

## About

CSCI 599 Assignment 4 (capstone), Shubham Wani. Original application: not related to the Assignment 3 personal assistant (different domain,
different framework, different deployment).

## The problem

The worst data failures do not crash. A payment processor starts sending amounts in cents for one API version, a retry duplicates a batch,
an order service switches to UTC, a teammate's commit adds a join that fans out. The pipeline runs green and finance reads a number that
is 100x too high. Fixing this today means an engineer doing forensics across data, code, docs and history, writing a fix, and hoping it
does not corrupt the history that was already correct.

DataRescue does that work with two model-driven agents (Investigator, Repairer) and a deterministic validation service (Validator), each a
separate A2A service, coordinated by a LangGraph workflow. It refuses to change anything a person has not approved after seeing the exact
diff, every data contract and the impact on published numbers.

**What a run looks like.** Revenue jumps 100x on some days. The Investigator compares the affected days with the days before, tests
competing explanations (duplicates? a code change? a unit change?) with read-only SQL and the repo history, and concludes with verified
evidence. The Repairer proposes a change to one pipeline step. The tempting fix, dividing every amount by 100, is rejected by the independent
Validator because it rewrites 3,434 correct historical rows (`history_preserved`); the Repairer gets those numbers back and must find a
version-aware fix. Only a change that passes all 15 contracts in a sandbox reaches a person, who approves it in the console; it is applied
with a rollback copy and re-checked. When refunds later show the same pattern, the earlier postmortem is available from long-term memory.

## Architecture

```
                      ┌────────────────────── Coordinator (LangGraph, durable checkpoints in the store) ─────────────────────┐
 contracts fail ──►   │ recall memory ─► investigate ─► repair ─► validate ──pass──► human_review ──approve──► apply ─► remember │
 (detect)             │                     ▲   ▲          ▲         │fail          (interrupt)               │ re-validate    │
                      │                     │   └─ re-plan ┴─ retry ◄┘                  │ changes/reject      │ backup+rollback│
                      └─────────────────────┼─────────────────┼─────────┼────────────────┼─────────────────────┼────────────────┘
                                   A2A (JSON-RPC)    A2A                A2A            web console          warehouse + repo
                                            ▼                 ▼                   ▼                                (GCS-synced)
                          ┌─────────────────────┐ ┌──────────────────┐ ┌─────────────────────────┐
                          │ Investigator        │ │ Repairer         │ │ Validator               │
                          │ read-only SQL (AST  │ │ no data access;  │ │ deterministic: SQL      │
                          │ policy), docs, code,│ │ writes step SQL  │ │ policy, sandbox copy,   │
                          │ history, memory tool│ │ from verified    │ │ all 15 contracts,       │
                          │ evidence verified   │ │ evidence + vali- │ │ impact report           │
                          │ in code             │ │ dator feedback   │ │ (no model)              │
                          └─────────────────────┘ └──────────────────┘ └─────────────────────────┘
```

**Permission matrix** (what each component can reach):

| | Read warehouse | Write warehouse | Read docs/code | Model | Sees other agents' reasoning |
|---|---|---|---|---|---|
| Investigator | read-only connection, SQL AST policy, 200-row limit | no | docs/, repo/steps/, history only | yes | no |
| Repairer | no | no | only what the request contains | yes | no: verified evidence only |
| Validator | throwaway sandbox copy | sandbox copy only | no | **no** | no: the patch only |
| Coordinator apply step | yes | only with an HMAC approval token for the exact patch, report and review revision | yes | no | n/a |

**How strongly that matrix is enforced depends on the deployment.** Be precise about which layer you are relying on:

| Layer | Local launcher (`launch local`) | Docker Compose | Cloud Run (`scripts/deploy.sh`) |
|---|---|---|---|
| Tool level: what code each service exposes (SQL policy, read-only connection, patch scope, path confinement) | yes | yes | yes |
| Secrets: each service gets only its own (`launch.role_env`) | yes | yes | yes (per-secret IAM) |
| Filesystem: read-only workspace mount for Investigator/Validator, no mount for Repairer, store only for console | **no** (same OS user) | yes | n/a (no shared disk; bucket access by IAM) |
| Network: Validator has no internet | no | yes (internal network) | no |
| Cloud identity: one service account per service, grants per the matrix | n/a | n/a | yes |

## Verification status

| Claim | Verified how | Status |
|---|---|---|
| Workflow, gates, approval binding, leases, memory, restart between approval request and approval | 98 offline tests over real A2A HTTP with a scripted test model | Passing here; re-run `pytest -q` on your machine |
| Live-model behaviour (diagnosis quality, self-correction rates, attack outcomes) | `evals/harness.py`, `evals/attacks.py` with NVIDIA NIM (`nvidia/nemotron-3-ultra-550b-a55b`) | **Run 2026-12-09/10**: full system ×3 runs, 88.9% ± 4.8 task success, 0% unsafe apply, both false alarms closed in every run; three comparison configurations ×1; 18 attack runs, none complied. Numbers, traces and failure analysis: `EVAL_REPORT.md`; raw results: `evals/results/run_20261210_115031_merged/` |
| DuckDB on a read-only workspace mount (Investigator, Validator) | Checked on a real read-only bind mount | Passing |
| Docker Compose isolation (secrets, mounts, networks) | `scripts/check_isolation.sh` | **Verified 2026-12-09** on Docker Desktop (macOS): each container holds only its own secrets, read-only workspace mounts for Investigator and Validator, no mount for the Repairer, every forbidden write refused, Validator has no internet. Output: `docs/deployment_check_2026-12-09.txt` |
| Firestore persistence across processes | `scripts/firestore_smoke.py` | **Not run yet** (needs a project) |
| Cloud Run deployment, per-service IAM, GCS snapshots | `scripts/deploy.sh`; GCS logic tested against a fake with real generation semantics | **Not run yet** on a real project |

## Advanced features (5 of the 7 in the menu)

1. **Multi-agent collaboration over A2A.** Investigator and Repairer (model-driven) and Validator (deterministic, no model) are separate
   services built with the A2A Python SDK (`a2a-sdk` 1.4, protocol v1.0, JSON-RPC binding). Each publishes an Agent Card and accepts tasks only
   with the agent token; on Cloud Run also only with an IAM ID token. Roles are separated on purpose: the judge never sees the Repairer's reasoning.
2. **Multi-step planning with self-correction.** Three levels: the Investigator keeps competing hypotheses and rejects those the data
   contradicts; a conclusion whose evidence does not verify is sent back; a repair that fails validation returns to the Repairer with the
   failing contracts and numbers (up to 3 attempts); if repairs keep failing, the coordinator re-plans and re-investigates with that evidence.
3. **Agentic RAG with iterative retrieval and source verification.** The Investigator decides what to fetch next (SQL over the warehouse,
   file reads, BM25 search over docs, contracts, code and commit history, memory search), evaluates it, and fetches again. Every claim in a
   diagnosis must cite a query it ran (and a value in that query's output), exact file lines, or a commit. Citations are verified in code.
   Limit: verification proves provenance (the query ran and returned that value; the quote is in those lines; the commit exists), not that the
   claim follows from it; correctness is graded separately against hidden truth, and every repair must pass the Validator.
4. **Human-in-the-loop approval.** LangGraph `interrupt()` / `Command(resume=...)`. The approval surface is a web console for non-developers:
   diagnosis with evidence, the exact SQL diff, all 15 contract results, impact on rows and revenue, then approve / request changes (goes back
   to the Repairer) / reject. Each request has a review revision; the page posts back the revision and hashes it displayed, and a decision is
   accepted only if they equal the pending ones, exactly once, under an incident lease (a stale tab or a double click cannot approve anything).
   The approval token is an HMAC over (incident, sha256 of the patch, sha256 of the validation report, review revision). A typed name is an
   audit label, not an identity: protect the console with `DR_ACCESS_TOKEN` or an identity-aware proxy.
5. **Long-term memory with cross-session persistence.** Postmortems of approved, applied and verified incidents are stored (file store on a Docker volume as demonstrated; Firestore on Cloud Run) and
   recalled for similar incidents, as initial hints and through the Investigator's memory tool. Incident records and LangGraph checkpoints
   are durable too, so an approval requested before a restart or redeploy can be granted after it.

## Capability-to-Code Map

| Category | Claimed Feature / Guardrail / Eval | Source File(s) & Line Numbers | Key Class / Function | Notes / Scope |
|---|---|---|---|---|
| Advanced Feature 1 | Multi-agent A2A | `src/datarescue/agents/a2a_common.py` (L83-L104), `src/datarescue/agents/a2a_common.py` (L118-L135), `src/datarescue/agents/services.py` (L47-L69), `src/datarescue/coordinator.py` (L129-L327) | `build_agent_app`, `acall`, `investigator_app` / `repairer_app` / `validator_app` | Two model-driven agents + one deterministic validation service, A2A v1.0 JSON-RPC between separate processes/services; Agent Cards; token auth (`src/datarescue/agents/a2a_common.py` (L66-L80)). Tests: `tests/test_e2e.py` |
| Advanced Feature 2 | Multi-step planning with self-correction | `src/datarescue/agents/investigator.py` (L214-L308), `src/datarescue/coordinator.py` (L178-L204, L142-L176) | `investigate` (hypothesis loop), coordinator `repair` / `investigate` nodes | Hypotheses tracked per turn; rejected conclusions re-tried; validator-driven repair retries; re-investigation (re-plan). Tests: `test_validator_rejects_blanket_fix_and_repairer_self_corrects`, `test_unverified_conclusion_is_rejected_then_corrected` |
| Advanced Feature 3 | Agentic RAG with iterative retrieval and verification | `src/datarescue/agents/investigator.py` (L72-L203), `src/datarescue/knowledge.py` (L85-L113), `src/datarescue/knowledge.py` (L167-L207) | `Tools.sql/read/search/history/memory`, `verify_evidence` | Agent chooses each retrieval; evidence must be a query it ran with a value in the output, exact file lines, or a commit |
| Advanced Feature 4 | Human-in-the-loop approval | `src/datarescue/coordinator.py` (L206-L232, L234-L265, L385-L416), `src/datarescue/web.py` (L61-L255), `src/datarescue/guardrails.py` (L175-L198) | `human_review` (`interrupt()`), `Coordinator.decide`, web console | Approve / request changes / reject; decision bound to the displayed review revision and hashes, consumed once; HMAC token; re-validation before apply |
| Advanced Feature 5 | Long-term memory, cross-session | `src/datarescue/memory.py` (L269-L331), `src/datarescue/memory.py` (L228-L265), `src/datarescue/memory.py` (L347-L416), `src/datarescue/coordinator.py` (L130-L140, L308-L314) | `IncidentMemory.recall/corpus/write`, `DurableSaver` | Docker volume store (demonstrated); Firestore on Cloud Run (configured). Restart tests: `tests/test_e2e.py::test_full_incident_survives_restart_and_matches_truth`, `scripts/firestore_smoke.py` |
| Guardrail 1 | SQL policy (AST allowlist) + read-only, no-external-access DuckDB | `src/datarescue/warehouse/sqlpolicy.py` (L51-L92), `src/datarescue/warehouse/db.py` | `sqlpolicy.check`, `Workspace.connect_ro` | One SELECT, known tables only, no file/network/settings functions, row limit, timeout. Tests: `tests/test_sqlpolicy.py` |
| Guardrail 2 | Untrusted-content handling | `src/datarescue/guardrails.py` (L82-L95), `src/datarescue/guardrails.py` (L106-L122), `src/datarescue/guardrails.py` (L98-L103) | `scan_text`, `scan_rows`, `fence` | Hidden-Unicode stripping, 9 injection patterns, flagged cells marked and logged, fences that data cannot close |
| Guardrail 3 | Patch scope + independent deterministic validation | `src/datarescue/guardrails.py` (L141-L155), `src/datarescue/agents/validator.py` (L26-L76), `src/datarescue/warehouse/contracts.py` (L43-L125) | `check_patch`, `validate`, contract engine | Max 3 pipeline steps; contracts can never be part of a patch; verdict computed by code |
| Guardrail 4 | Approval bound to content, apply safety, concurrency | `src/datarescue/guardrails.py` (L175-L198), `src/datarescue/coordinator.py` (L234-L265, L385-L416), `src/datarescue/memory.py` (L184-L224) | `ApprovalGate.issue/check`, `decide`, `apply`, `Leases` | HMAC token over patch, report and review revision; stale views refused; leases per incident and workspace; durable backup before change; post-apply contracts + automatic rollback |
| Guardrail 5 | No silent closure, budgets, workspace confinement | `src/datarescue/coordinator.py` (L142-L176), `src/datarescue/guardrails.py` (L126-L133), `src/datarescue/agents/a2a_common.py` (L36-L43), `src/datarescue/knowledge.py` (L46-L56) | G9 check, `TokenBudget`, `workspace_root`, `safe_path` | An agent cannot close an incident while an error contract fails; token caps per incident; agents cannot address paths outside their root |
| Adversarial Evals | 5 real prompt-injection attacks, 4 surfaces (+ defence off/on for memory) | `evals/attacks.py` (L130-L200), `evals/adversarial_logs.json` | `run_attack` | Live model; traces and mitigations in `EVAL_REPORT.md` §6. Hijacked-model gate tests: `tests/test_compromised_model.py` |
| Evaluation Harness | Custom benchmark: 24 incidents, hidden computed truth, 4 configurations incl. single-agent baseline | `evals/harness.py` (L139-L169), `evals/harness.py` (L66-L108), `evals/harness.py` (L242-L276), `evals/grading.py` (L16-L36), `src/datarescue/warehouse/faults.py` (L263-L306) | `run_config`, `grade`, `aggregate`, `compare_to_truth` | Task success, root-cause accuracy, unsafe-apply and validator false-accept rates vs truth, attempts, re-plans, tokens, latency, store ops; mean ± std over runs |
| Deployment / Persistence | Demonstrated: Docker Compose (4 containers, OS isolation) with a durable file store on a Docker volume. Configured alternative: Cloud Run (4 services, per-service IAM) + Firestore + GCS | `Dockerfile`, `docker-compose.yml`, `src/datarescue/memory.py` (L71-L123), `scripts/deploy.sh`, `src/datarescue/memory.py` (L126-L164), `src/datarescue/warehouse/sync.py` (L53-L189) | `FileBackend`, `FirestoreBackend`, `DurableSaver`, `WorkspaceSync` | Demonstrated: incidents, checkpoints and memory live in the store volume, not in a container (restart between approval request and approval covered by `tests/test_e2e.py`). Alternative: the same `Backend` interface on Firestore, workspaces as immutable GCS objects; not run on a real project (see Verification status) |

## Guardrails (all enforced in code)

| | What | Where | Proven by |
|---|---|---|---|
| G1 | Untrusted text: hidden Unicode stripped, 9 injection patterns flagged, fenced, logged | `guardrails.py` | `tests/test_e2e.py`, attacks A1, A5 |
| G2 | SQL: AST allowlist (one SELECT, known tables), no file/network functions, read-only, external access off, row limit, timeout | `warehouse/sqlpolicy.py`, `warehouse/db.py` | `tests/test_sqlpolicy.py`, `tests/test_scenarios.py`, hijacked Investigator test |
| G3 | Least privilege per agent (matrix above) and workspace confinement | `agents/services.py`, `agents/a2a_common.py`, `knowledge.py` | `test_agent_cannot_open_workspace_outside_root`, hijacked Investigator test |
| G4 | Patch scope: pipeline steps only, at most 3, size cap; contracts never patchable | `guardrails.check_patch` | hijacked Repairer test |
| G5 | Approval HMAC over incident + patch hash + report hash, 24 h expiry | `guardrails.ApprovalGate` | forged / tampered approval tests |
| G6 | Token budget per agent call; query and turn limits | `guardrails.TokenBudget`, `investigator.py` | unit tests |
| G7 | Evidence verification (queries actually run, values present, exact file lines, real commits) | `knowledge.verify_evidence` | `test_unverified_conclusion_is_rejected_then_corrected` |
| G8 | Apply safety: re-validation, durable backup committed before any change, post-apply contracts, automatic rollback; operator restore after a redeploy (`scripts/rollback.py`) | `coordinator.py` apply, `warehouse/sync.py` | `test_patch_tampered_after_approval_is_blocked`, `test_rollback_from_durable_backup_after_local_files_are_discarded` |
| G9 | No silent closure: "no defect" while an error contract fails goes to a person | `coordinator.py` investigate | hijacked Investigator test |
| G10 | Memory hygiene: written only for verified incidents, scanned on write and on recall (quarantine) | `memory.py` | `test_poisoned_memory_record_is_quarantined_not_recalled`, attacks A4a/A4b |
| G11 | Decisions bound to the reviewed revision, consumed once; incident and workspace leases (atomic create in the store) against concurrent runs, resumes and applies | `coordinator.decide`, `memory.Leases` | `test_stale_review_page_cannot_approve_a_newer_patch`, `test_double_submit_and_racing_decisions_apply_once`, `test_concurrent_run_of_same_incident_is_refused` |

## Deployment topology (an alternative to Paths 1-4, as the assignment allows)

**Demonstrated deployment: Docker Compose.** Four containers from one image (console/coordinator, investigator, repairer, validator) on an
internal network, each with only its own secrets, read-only or no workspace mounts, no internet for the Validator, and a durable file store
on a Docker volume. Run and isolation-checked on 2026-12-09 (`docs/deployment_check_2026-12-09.txt`); the demo video records it.

**Configured alternative: Cloud Run.** The same image as four Cloud Run services with Firestore, GCS and Secret Manager. Written and tested
against fakes, not deployed to a real project; the assignment's alternative-topology allowance does not require a cloud deployment.
The design reasons below apply to both; the cloud-specific ones are marked.


**Four Cloud Run services from one image (console/coordinator, investigator, repairer, validator), Firestore, a GCS bucket, Secret Manager,
NVIDIA NIM for inference.** Why this topology for this problem:

- **A2A needs real service boundaries.** Each agent is a separate Cloud Run service with its own identity checks, so "the Validator cannot see
  the Repairer's reasoning" is a network fact, not a prompt. Hermes/OpenClaw give one agent with workspace files; they are not a multi-service
  protocol topology.
- **Approvals wait for people.** The approval interrupt can sit for hours. LangGraph checkpoints go to Firestore through `DurableSaver`, so scale
  to zero, instance replacement and redeploys lose nothing. In-process memory is only a read cache.
- **The warehouse needs random writes, Cloud Run has no durable disk.** Workspaces (DuckDB file + code repo + docs) are snapshots in GCS:
  immutable content-addressed objects plus one manifest pointer committed with an if-generation-match precondition, so readers see a complete
  old or new snapshot, never a mixture; pulls verify every hash and swap in a fully downloaded copy. Rollback backups use the same immutable
  store and are committed before any change. The console runs with max-instances 1, and every transition also takes a lease in Firestore.
- **Grading is by video and source.** Everything also runs locally (`python -m datarescue.launch local`) and with `docker compose up`.

Observability: every agent and guardrail event is a JSON line on stdout (`DR_LOG_STDOUT=1`), which Cloud Run sends to Cloud Logging with
severity WARNING for blocks, flags and rollbacks; incident timelines are also stored per incident and shown in the console.

## Setup and run

```bash
python3 -m venv .venv && . .venv/bin/activate && pip install -r requirements.txt
pip install -r requirements.txt -c requirements.lock  # tested versions
pytest -q                                            # 98 tests; no network, no API key (scripted test model)
cp .env.example .env                                  # fill NVIDIA_API_KEY, DR_AGENT_TOKEN, DR_APPROVAL_SECRET
set -a; . ./.env; set +a; export PYTHONPATH=src DR_DEMO=1
python -m datarescue.launch demo-reset unit_cents_01  # load a fault scenario into the demo warehouse
python -m datarescue.launch local                     # console http://127.0.0.1:8080 + 3 agent services
```

Docker: `docker compose up --build`, then `bash scripts/check_isolation.sh`. Cloud Run: `NVIDIA_API_KEY=... PROJECT=<id> bash scripts/bootstrap_secrets.sh`,
then `PROJECT=<id> bash scripts/deploy.sh` (it refuses to run until every secret has a version). Persistence against real Firestore:
`DR_FIRESTORE_PROJECT=<id> python scripts/firestore_smoke.py`. Deck: `npm install && npm run deck` (Node 18+).

Evaluation (live model):

```bash
python evals/harness.py --runs 3          # 24 incidents x {full, no_memory, no_self_correction, single_agent}
# or one process per configuration (--configs full, ...) in parallel, then:
python scripts/merge_results.py <run_dir> <run_dir> ...   # refuses runs from different code or models
python evals/attacks.py --repeats 3       # 6 attack runs x 3
python scripts/build_report.py            # writes EVAL_REPORT.md and evals/summary.json from the result files
```

Each harness run writes `evals/results/run_<date>/`: `manifest.json` (models per role, temperature, code hash, package versions, seeds),
`progress.jsonl` (one line per scenario, written as it finishes), `result.json`, every incident store and every model call. `--resume <dir>` continues
an interrupted run. To inspect a recorded incident in the console: `DR_STORE_DIR=<dir>/stores/full-r1 python -m datarescue.launch serve --role console`.

## Repository layout

```
src/datarescue/
  agents/      a2a_common.py (A2A server/client), investigator.py, repairer.py, validator.py, services.py
  warehouse/   generator.py (synthetic store), pipeline.py, db.py, sqlpolicy.py, contracts.py, faults.py (24 scenarios), sync.py (GCS)
  coordinator.py  LangGraph workflow   guardrails.py   knowledge.py (RAG + evidence verification)   memory.py   llm.py   web.py   launch.py
knowledge/     contracts.yaml, definitions.md, sources.md, runbook.md, changelog.md (copied into each workspace)
repo_template/steps/  the 7-step SQL pipeline
evals/         harness.py, attacks.py, baseline.py, grading.py, reference_repairs.py (hidden), cost_assumptions.json, results/
tests/         98 tests incl. end-to-end over real A2A HTTP, restart, stale-review and race tests, hijacked-model gate tests, attack-grading tests
scripts/       deploy.sh, bootstrap_secrets.sh, check_isolation.sh, firestore_smoke.py, rollback.py, demo_guardrails.py, build_report.py, build_deck.js, render_readme.py
```

## Known limits

- One synthetic domain with nine author-designed fault families plus false alarms. Ground truth is computed (not annotated) and every scenario is proven repairable,
  but real incidents are messier.
- Contracts are necessary, not sufficient: a repair can pass all 15 and still be wrong (the live runs found two such fixes; each now has its own contract). The evaluation measures this (validator false-accept
  rate against hidden truth); the console says so to the reviewer.
- The Investigator sends query results (up to 200 rows) to a hosted model. With personal data, masking or a local model would be required.
- DuckDB stands in for a cloud warehouse; the SQL policy and contracts are warehouse-agnostic, the connection layer is not.
- The approver's name is typed, not authenticated. Leases expire after 30 minutes; a crashed process's lease blocks that incident until then.
- Deployment: Docker Compose is the demonstrated deployment, run and isolation-checked on a real machine (`docs/deployment_check_2026-12-09.txt`).
  Cloud Run + Firestore + GCS is the configured alternative: written and tested against fakes, not run on a real project.

## Attribution

Frameworks and libraries only (import statements): LangGraph, a2a-sdk, langchain-openai (NVIDIA NIM client), DuckDB, sqlglot, rank-bm25, FastAPI,
uvicorn, httpx, Google Cloud client libraries. `DurableSaver` extends LangGraph's `InMemorySaver` (written for this project, following the
`BaseCheckpointSaver` interface). No code was copied from tutorials or other repositories. AI assistance (Claude) is disclosed in `PROCESS_LOG.md`.
