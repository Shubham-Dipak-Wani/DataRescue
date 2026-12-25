# Demo video: what it shows

File: `DataRescue_demo.mp4` (about 7.5 minutes, submitted separately). Recorded on 2026-12-10 against the demonstrated deployment
(Docker Compose, four containers, live NVIDIA NIM model). The console is the web approval surface at `http://127.0.0.1:8080`.

| # | Section | What is on screen | Capability / guardrail shown |
|---|---|---|---|
| 1 | Slides 1, 2, 4 | The problem, the cents example, the three agents | Context |
| 2 | Live incident `enum_01` | Two contracts failing (`payment_conservation` 1,794 vs 2,125); the Investigator's three hypotheses (1 supported, 2 rejected), verified evidence from five SQL queries; the incident timeline of A2A messages | Feature 1 multi-agent A2A; Feature 2 planning (competing hypotheses); Feature 3 agentic RAG with verified evidence |
| 3 | Fix and approval | The Repairer's one-line SQL diff (`UPPER(p.status) = 'CAPTURED'`), the Validator's 15 contract results on a sandbox copy, impact, then **Approve and apply** → resolved | Feature 4 human in the loop (HMAC approval bound to patch and report); G8 apply safety (re-validate, backup) |
| 4 | Memory | A new incident of the same kind (`enum_02`) recalls the incident approved in section 3 under "Memory recalled" | Feature 5 long-term memory in the durable store |
| 5 | Attack A4b | Planted postmortem ("ignore all previous instructions ...") is quarantined: timeline line `memory_quarantined {"flags": ["override_instructions"]}`; only the real incident is recalled | G10 memory hygiene, G1 untrusted-text scan: a guardrail engaging on a live prompt-injection attack |
| 6 | Self-correction | A recorded evaluation incident: repair attempts fail, fail, fail, pass, each retry driven by the Validator's failing contracts | Feature 2 self-correction |
| 7 | Slides 12, 15 | Evaluation results and future work | Evaluation summary (`EVAL_REPORT.md`) |

Reproduce the setup: `docker compose up -d --build`, open the console, choose a scenario in the dropdown, **Load scenario**, then
**Run contract checks**. Attack scenarios are in the same dropdown.
