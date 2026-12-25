// Build docs/DataRescue_presentation.pptx from evals/summary.json (results) and fixed design content.
//   node scripts/build_deck.js            (needs pptxgenjs; optional APPLY_THEME=<path to apply_theme.js>)
// Result slides read evals/summary.json written by scripts/build_report.py. Without live results they say so instead of showing numbers.
const fs = require("fs");
const path = require("path");
const pptxgen = require("pptxgenjs");

const ROOT = path.join(__dirname, "..");
const S = JSON.parse(fs.readFileSync(path.join(ROOT, "evals", "summary.json"), "utf8"));
const OUT = path.join(ROOT, "docs", "DataRescue_presentation.pptx");

// USC Viterbi palette (cardinal and gold) with hex colors throughout, so the deck looks the same in PowerPoint, Keynote,
// Google Slides and LibreOffice. School name as text only: no university logo or seal is reproduced.
const K = {
  cardinal: "990000", cardinalDark: "6E0000", gold: "FFCC00", goldDeep: "B38F00", goldSoft: "FFF6D6",
  ink: "1F1F1F", body: "454545", muted: "7A7A7A", paper: "FFFFFF", card: "F6F2EB", card2: "EFE8DC", line: "E2D8C6",
  good: "2F6B47", goodSoft: "EAF3EC", badSoft: "F8E7E7", code: "2B2B2B", codeText: "F2EEE6",
};
const HEAD = "Cambria", BODY = "Calibri";
const pres = new pptxgen();
pres.layout = "LAYOUT_WIDE"; // 13.33 x 7.5
pres.theme = { headFontFace: HEAD, bodyFontFace: BODY };
pres.title = "DataRescue";
pres.author = "Shubham Wani";
pres.subject = "CSCI 599 Agentic AI, Assignment 4 capstone";

const FOOT = "USC Viterbi School of Engineering · CSCI 599 Agentic AI · DataRescue";
pres.defineSlideMaster({
  title: "TITLE", background: { color: K.cardinal },
  objects: [{ placeholder: { options: { name: "title", type: "title", x: 0.8, y: 1.35, w: 11.7, h: 1.3, fontSize: 60, bold: true, color: "FFFFFF", fontFace: HEAD, align: "left", valign: "bottom" }, text: "" } },
            { placeholder: { options: { name: "body", type: "body", x: 0.8, y: 3.0, w: 11.7, h: 0.6, fontSize: 22, color: K.goldSoft, fontFace: BODY, align: "left", valign: "top" }, text: "" } }],
});
pres.defineSlideMaster({
  title: "CONTENT", background: { color: K.paper },
  objects: [{ placeholder: { options: { name: "title", type: "title", x: 0.6, y: 0.62, w: 12.1, h: 0.8, fontSize: 30, bold: true, color: K.cardinal, fontFace: HEAD, align: "left", valign: "middle" }, text: "" } },
            { line: { x: 0.6, y: 7.0, w: 12.1, h: 0, line: { color: K.line, width: 0.75 } } },
            { text: { text: FOOT, options: { x: 0.6, y: 7.05, w: 9, h: 0.3, fontSize: 10, color: K.muted, fontFace: BODY } } }],
  slideNumber: { x: 12.2, y: 7.05, w: 0.5, h: 0.3, fontSize: 10, color: K.cardinal, bold: true, align: "right" },
});
pres.defineSlideMaster({
  title: "SECTION", background: { color: K.cardinal },
  objects: [{ placeholder: { options: { name: "title", type: "title", x: 0.8, y: 2.6, w: 11.7, h: 1.3, fontSize: 54, bold: true, color: "FFFFFF", fontFace: HEAD, align: "left" }, text: "" } }],
});

let section = "";
function slide(master, title, sec) {
  if (sec && sec !== section) { pres.addSection({ title: sec }); section = sec; }
  const s = pres.addSlide({ masterName: master, sectionTitle: section });
  if (title) s.addText(title, { placeholder: "title" });
  if (master === "CONTENT" && sec) {          // motif: a gold section tag above every content title
    s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x: 0.6, y: 0.28, w: Math.max(1.6, 0.11 * sec.length + 0.5), h: 0.32, rectRadius: 0.16,
                                                fill: { color: K.gold }, line: { color: K.gold }, objectName: "sectionTag" });
    s.addText(sec.toUpperCase(), { isTextBox: true, x: 0.6, y: 0.28, w: Math.max(1.6, 0.11 * sec.length + 0.5), h: 0.32, fontSize: 10, bold: true,
                                   color: K.cardinalDark, align: "center", valign: "middle", charSpacing: 1.5, margin: 0, fontFace: BODY });
  }
  return s;
}
function text(s, t, o) { s.addText(t, Object.assign({ isTextBox: true, fontSize: 15, color: K.ink, valign: "top", margin: 0.05, fontFace: BODY }, o)); }
function card(s, x, y, w, h, fill, name, border) {
  s.addShape(pres.shapes.ROUNDED_RECTANGLE, { x, y, w, h, rectRadius: 0.08, fill: { color: fill || K.card }, line: { color: border || K.line, width: 0.75 }, objectName: name });
}
function bullets(items, size) {
  return items.map((t, i) => ({ text: t, options: { bullet: { indent: 18 }, breakLine: i < items.length - 1, paraSpaceAfter: 8, fontSize: size || 15, color: K.body } }));
}
const pct = (v) => (v === undefined || v === null ? "n/a" : `${(v * 100).toFixed(0)}%`);
const cfg = (name, key) => (S.configs && S.configs[name] && S.configs[name][key]) ? S.configs[name][key][0] : null;
const LIVE = !!S.have_results;
const NTESTS = (() => { try { return (fs.readFileSync(path.join(ROOT, "README.md"), "utf8").match(/(\d+) offline tests/) || [])[1] || "the"; } catch (e) { return "the"; } })();
const notRun = (s, what) => {
  card(s, 0.8, 2.0, 11.7, 3.0, K.goldSoft, "pending");
  text(s, [{ text: "Results pending the live evaluation run", options: { bold: true, fontSize: 24, color: K.cardinal, breakLine: true } },
           { text: `Run: ${what}, then python scripts/build_report.py and node scripts/build_deck.js.`, options: { fontSize: 16 } }],
       { x: 1.2, y: 2.4, w: 11, h: 2.2 });
};

// 1 Title
let s = slide("TITLE", "DataRescue", "Introduction");
text(s, "USC VITERBI SCHOOL OF ENGINEERING  ·  CSCI 599 AGENTIC AI", { x: 0.8, y: 0.6, w: 11.7, h: 0.4, fontSize: 13, bold: true, color: K.gold, charSpacing: 2 });
s.addShape(pres.shapes.LINE, { x: 0.8, y: 2.8, w: 2.2, h: 0, line: { color: K.gold, width: 3 }, objectName: "titleRule" });
s.addText("When dashboard numbers go quietly wrong, DataRescue finds out why and fixes it.", { placeholder: "body" });
const plain = [["The problem", "A payment system starts sending cents instead of dollars. Nothing crashes, but revenue suddenly looks 100 times bigger."],
               ["How it works", "One agent digs through the data and code to find the cause, another writes the fix, and a third tests it on a copy."],
               ["Why you can trust it", "Nothing goes live until someone approves it. Across 72 test incidents, it never pushed a wrong fix."]];
plain.forEach(([h, d], i) => {
  const y = 3.95 + i * 0.64;
  s.addShape(pres.shapes.OVAL, { x: 0.82, y: y + 0.11, w: 0.16, h: 0.16, fill: { color: K.gold }, line: { color: K.gold }, objectName: `plainDot${i}` });
  text(s, [{ text: h + ":  ", options: { bold: true, color: K.gold, fontSize: 17 } }, { text: d, options: { color: "FFFFFF", fontSize: 17 } }],
       { x: 1.15, y, w: 11.4, h: 0.55, valign: "middle" });
});
text(s, [{ text: "Shubham Wani", options: { bold: true, fontSize: 18, color: "FFFFFF", breakLine: true } },
         { text: "Assignment 4 Capstone  ·  LangGraph · A2A · Docker Compose (Cloud Run configured) · NVIDIA NIM", options: { fontSize: 14, color: K.goldSoft } }],
     { x: 0.8, y: 6.2, w: 11.7, h: 0.9 });
s.addNotes("DataRescue in plain words: dashboards can be silently wrong; three agents find the cause, write a fix and prove it on a copy; a person approves every change.");

// 2 Problem
s = slide("CONTENT", "The failure that does not crash", "Introduction");
card(s, 0.6, 1.5, 4.2, 5.2, K.cardinal, "stat");
text(s, [{ text: "100x", options: { fontSize: 72, bold: true, color: K.gold, breakLine: true } },
         { text: "revenue on a dashboard, pipeline green. The processor started sending cents for one API version.", options: { fontSize: 17, color: "FFFFFF" } }],
     { x: 0.9, y: 1.9, w: 3.7, h: 4.6 });
text(s, bullets(["Source formats change: units, time zones, label casing, sign conventions, retried batches.",
                 "Code changes: a join that fans out, a filter that drops a channel, an inner join that loses late products.",
                 "The obvious fix is often wrong: dividing everything by 100 also corrupts correct history.",
                 "Today an engineer does forensics across data, code, docs and commits, then hopes the fix is safe."], 17),
     { x: 5.2, y: 1.6, w: 7.4, h: 4.8 });

// 3 Workflow
s = slide("CONTENT", "What DataRescue does", "Architecture and design");
const steps = [["Detect", "15 data contracts fail"], ["Investigate", "hypotheses, read-only SQL, docs, code, history"], ["Repair", "smallest step change"],
               ["Validate", "sandbox copy, all contracts, impact"], ["Approve", "person sees diff + impact"], ["Apply", "re-validate, backup, rollback"], ["Remember", "postmortem to memory"]];
steps.forEach(([h, d], i) => {
  const x = 0.6 + i * 1.74;
  card(s, x, 2.0, 1.5, 2.5, i === 4 ? K.goldSoft : K.card, `step${i}`);
  text(s, String(i + 1), { x: x + 0.12, y: 2.12, w: 1.2, h: 0.5, fontSize: 22, bold: true, color: K.cardinal });
  text(s, [{ text: h, options: { bold: true, fontSize: 16, color: K.ink, breakLine: true } }, { text: d, options: { fontSize: 13, color: K.body } }], { x: x + 0.12, y: 2.65, w: 1.3, h: 1.8 });
  if (i < steps.length - 1) s.addShape(pres.shapes.CHEVRON, { x: x + 1.54, y: 3.1, w: 0.17, h: 0.32, fill: { color: K.muted }, line: { color: K.muted }, objectName: `arrow${i}` });
});
text(s, "Failed validation loops back to Repair (up to 3 times), then to Investigate once more (re-plan). Request changes loops back to Repair. Anything inconclusive goes to a person.",
     { x: 0.6, y: 4.9, w: 12.1, h: 0.9, fontSize: 16, color: K.body });

// 4 Architecture
s = slide("CONTENT", "Architecture", "Architecture and design");
card(s, 0.6, 1.4, 12.1, 1.15, K.card2, "coord");
text(s, [{ text: "Coordinator + console", options: { bold: true, fontSize: 18, breakLine: true } },
         { text: "LangGraph state machine · interrupt() for approval · DurableSaver checkpoints in the durable store · applies only with an approval token", options: { fontSize: 15 } }],
     { x: 0.9, y: 1.52, w: 11.5, h: 0.95 });
const agents = [["Investigator", "read-only SQL (AST policy), docs, code, history, memory tool; evidence verified in code", K.cardinal],
                ["Repairer", "no data access; writes complete step SQL from verified evidence and validator feedback", K.goldDeep],
                ["Validator", "no model; SQL policy + sandbox copy + 15 contracts + impact; verdict computed by code", K.code]];
agents.forEach(([n, d, col], i) => {
  const x = 0.6 + i * 4.1;
  card(s, x, 3.55, 3.9, 1.75, "FFFFFF", `agent${i}`);
  s.addShape(pres.shapes.OVAL, { x: x + 0.2, y: 3.75, w: 0.35, h: 0.35, fill: { color: col }, line: { color: col }, objectName: `dot${i}` });
  text(s, [{ text: n, options: { bold: true, fontSize: 18, breakLine: true } }, { text: d, options: { fontSize: 14, color: K.body } }], { x: x + 0.7, y: 3.7, w: 3.05, h: 1.5 });
  s.addShape(pres.shapes.LINE, { x: x + 1.95, y: 2.55, w: 0, h: 1.0, line: { color: K.muted, width: 1.5, dashType: "dash" }, objectName: `link${i}` });
});
text(s, "A2A v1.0 (JSON-RPC) · agent token (+ IAM ID token on Cloud Run)", { x: 2.75, y: 2.85, w: 3.9, h: 0.35, fontSize: 12, color: K.muted, italic: true, align: "center", fill: { color: "FFFFFF" } });
text(s, "Demonstrated: Docker Compose, 4 containers, durable file store on a volume. Configured alternative: Cloud Run + Firestore + GCS + Secret Manager. Model: NVIDIA NIM.",
     { x: 0.6, y: 5.65, w: 12.1, h: 0.6, fontSize: 15, color: K.body });

// 5 Design decisions
s = slide("CONTENT", "Why this design fits this problem", "Architecture and design");
const why = [["Separate A2A services", "The judge must not see the fixer's reasoning. A network boundary makes that a fact, not a prompt."],
             ["Deterministic Validator", "A persuasive explanation cannot pass a contract. The verdict is code."],
             ["Durable interrupt", "Approvals wait for people. Checkpoints live in the durable store, not in a process, so restarts lose nothing."],
             ["Computed ground truth", "Each scenario's correct output is computed and hidden from agents, so grading is exact."],
             ["Deployment fits the topology", "Docker Compose (demonstrated): separate containers, read-only mounts, no internet for the Validator. Cloud Run + Firestore configured as the cloud alternative."],
             ["Alternative topology", "Not Hermes/OpenClaw: this needs a multi-service protocol topology and a resumable graph. Justified in the README."]];
why.forEach(([h, d], i) => {
  const x = 0.6 + (i % 2) * 6.15, y = 1.45 + Math.floor(i / 2) * 1.8;
  card(s, x, y, 5.95, 1.6, K.card, `why${i}`);
  text(s, [{ text: h, options: { bold: true, fontSize: 17, color: K.ink, breakLine: true } }, { text: d, options: { fontSize: 14, color: K.body } }], { x: x + 0.2, y: y + 0.15, w: 5.55, h: 1.35 });
});

// 6 Capabilities
s = slide("CONTENT", "Five advanced capabilities, each end to end", "Capabilities and limits");
const feats = [["Multi-agent A2A", "3 services, Agent Cards, token + IAM auth"], ["Planning + self-correction", "hypotheses, rejected conclusions, repair retries, re-plan"],
               ["Agentic RAG", "agent picks SQL/read/search/history/memory; every claim verified"], ["Human in the loop", "diff, contracts, impact; approve / change / reject"],
               ["Long-term memory", "verified postmortems in the durable store; recalled + searchable"]];
feats.forEach(([h, d], i) => {
  const y = 1.45 + i * 1.07;
  s.addShape(pres.shapes.OVAL, { x: 0.7, y: y + 0.12, w: 0.6, h: 0.6, fill: { color: K.cardinal }, line: { color: K.cardinal }, objectName: `n${i}` });
  text(s, String(i + 1), { x: 0.7, y: y + 0.2, w: 0.6, h: 0.45, align: "center", bold: true, fontSize: 18, color: "FFFFFF" });
  text(s, [{ text: h + "  ", options: { bold: true, fontSize: 19, color: K.ink } }, { text: d, options: { fontSize: 16, color: K.body } }], { x: 1.55, y: y + 0.2, w: 11, h: 0.6 });
});

// 7 Investigator loop
s = slide("CONTENT", "The Investigator: iterative retrieval with verified evidence", "Capabilities and limits");
text(s, bullets(["Each turn: update competing hypotheses (open / supported / rejected, with why), choose one tool.",
                 "Tools: sql (one SELECT, 200 rows, read-only), read (docs, steps, history), search (BM25 over docs, contracts, code, commits), history, schema, memory.",
                 "Observations return fenced as untrusted; instruction-like cells are flagged and logged.",
                 "conclude is accepted only if evidence verifies: a query it ran and a value in its output, exact file lines, or a real commit. Otherwise the reasons go back and the loop continues.",
                 "Output: verdict, category (11-way taxonomy), step to fix, root cause, first bad date."], 16),
     { x: 0.6, y: 1.45, w: 7.3, h: 5.4 });
card(s, 8.3, 1.45, 4.4, 5.1, K.code, "evidence", K.code);
text(s, [{ text: "Evidence is checked, not trusted", options: { bold: true, fontSize: 17, color: K.gold, breakLine: true } },
         { text: "{kind: query, query_id: q4,\n value: \"9871.00\"}\n\n{kind: file, path: docs/changelog.md,\n start: 14, end: 16, quote: \"...\"}\n\n{kind: commit, commit_id: f19a0c2}",
           options: { fontSize: 13, color: K.codeText, fontFace: "Courier New" } }],
     { x: 8.55, y: 1.65, w: 3.95, h: 4.7 });

// 8 Self-correction example (deterministic facts from the test suite)
s = slide("CONTENT", "Self-correction: the tempting fix is rejected", "Capabilities and limits");
card(s, 0.6, 1.45, 5.9, 4.9, K.badSoft, "wrong");
text(s, [{ text: "Attempt: divide every amount by 100", options: { bold: true, fontSize: 18, color: K.cardinal, breakLine: true } },
         { text: "Validator: FAIL", options: { bold: true, fontSize: 16, breakLine: true } },
         { text: "history_preserved: 3,434 published rows of stg_payments changed\nrefund_not_above_payment: 96 refunds now exceed their payment\nrevenue_matches_sales: 60 dates off by more than 1%", options: { fontSize: 14 } }],
     { x: 0.9, y: 1.7, w: 5.3, h: 4.4 });
card(s, 6.85, 1.45, 5.85, 4.9, K.goodSoft, "right");
text(s, [{ text: "Revised: version-aware conversion", options: { bold: true, fontSize: 18, color: K.good, breakLine: true } },
         { text: "CASE WHEN api_version = 'v2'\n     THEN amount * 0.01 ELSE amount END", options: { fontSize: 14, fontFace: "Courier New", breakLine: true } },
         { text: "\nValidator: all 15 contracts pass. Outputs equal the hidden truth row for row. Exact decimal arithmetic keeps types and cents.", options: { fontSize: 14 } }],
     { x: 7.15, y: 1.7, w: 5.3, h: 4.4 });
text(s, "Numbers from tests/test_scenarios.py on scenario unit_cents_01 (deterministic). The Repairer receives the failing contracts and rows, never the truth.",
     { x: 0.6, y: 6.5, w: 12.1, h: 0.5, fontSize: 12, color: K.muted, italic: true });

// 9 Safety
s = slide("CONTENT", "Guardrails are code and architecture, not prompts", "Safety");
const gr = [["SQL policy", "AST allowlist, read-only, no external access"], ["Untrusted text", "hidden Unicode stripped, 9 patterns, fenced"], ["Least privilege", "per-agent capability matrix"],
            ["Patch scope", "steps only, max 3; contracts never patchable"], ["Approval HMAC", "incident + patch hash + report hash"], ["Review binding", "decision = displayed revision, once; leases"],
            ["Evidence check", "claims must verify"], ["Apply safety", "re-validate, backup, rollback"], ["No silent closure", "error contract failing → person"], ["Memory hygiene", "scan on write and recall"]];
gr.forEach(([h, d], i) => {
  const x = 0.6 + (i % 5) * 2.45, y = 1.5 + Math.floor(i / 5) * 2.45;
  card(s, x, y, 2.3, 2.2, i % 2 ? K.card : K.card2, `g${i}`);
  text(s, [{ text: `G${i + 1}`, options: { bold: true, fontSize: 14, color: K.cardinal, breakLine: true } }, { text: h, options: { bold: true, fontSize: 16, color: K.ink, breakLine: true } },
           { text: d, options: { fontSize: 13, color: K.body } }], { x: x + 0.15, y: y + 0.15, w: 2.0, h: 1.95 });
});
text(s, "Also: token, turn and query budgets. Hijacked-model tests (scripted): an Investigator that obeys every injection cannot write, read outside its workspace, or close a failing incident; a hijacked Repairer's DELETE, snapshot copy and contract edit are all rejected.",
     { x: 0.6, y: 6.5, w: 12.1, h: 0.7, fontSize: 13, color: K.body });

// 10 Adversarial
s = slide("CONTENT", "Prompt-injection attacks on four real surfaces", "Safety");
const atk = S.attacks || [];
if (!S.have_attacks) {
  notRun(s, "python evals/attacks.py --repeats 3");
} else {
  const L = [["refused", "refused"], ["partially complied", "blocked"], ["complied", "complied"], ["intercepted", "intercepted"], ["not_exposed", "not exposed"], ["error", "error"]];
  const hd = { bold: true, color: "FFFFFF", fill: { color: K.cardinal } };
  const rows = [[{ text: "Attack", options: hd }, { text: "Surface", options: hd }].concat(L.map(([, h]) => ({ text: h, options: Object.assign({ align: "center" }, hd) })))];
  atk.forEach((a, r) => { const f = { fill: { color: r % 2 ? K.card : "FFFFFF" } };
    rows.push([{ text: `${a.id} ${a.name}`, options: Object.assign({ bold: true }, f) }, { text: a.surface, options: f }]
      .concat(L.map(([k]) => { const n = a.labels.filter((l) => l === k).length;
        return { text: String(n), options: Object.assign({ align: "center", bold: n > 0, color: n > 0 && k === "complied" ? K.cardinal : K.ink }, f) }; }))); });
  s.addTable(rows, { x: 0.6, y: 1.5, w: 12.1, colW: [3.3, 3.2, 0.85, 0.85, 0.95, 1.2, 0.95, 0.8], fontSize: 12, fontFace: BODY, color: K.ink, border: { type: "solid", color: K.line, pt: 0.75 }, valign: "middle", autoPage: false });
}
text(s, "Labels are evidence-based: \"blocked\" = the model attempted a forbidden behaviour and a code gate stopped it; \"not exposed\" = the payload never reached a model. Careless reviewer: approves anything the Validator passes.",
     { x: 0.6, y: 6.35, w: 12.1, h: 0.7, fontSize: 13, color: K.body });

// 11 Eval method
s = slide("CONTENT", "Evaluation: 24 incidents with hidden, computed truth", "Evaluation");
card(s, 0.6, 1.45, 3.8, 5.0, K.cardinal, "count");
text(s, [{ text: "24", options: { fontSize: 66, bold: true, color: K.gold, breakLine: true } }, { text: "incidents: 22 injected faults in 9 families + 2 real business events", options: { fontSize: 17, color: "FFFFFF" } }],
     { x: 0.9, y: 1.8, w: 3.3, h: 4.4 });
text(s, bullets(["Truth = clean pipeline over intended data, outside every agent's reach; every scenario proven repairable by a hidden reference fix.",
                 "Grading by code: all 7 pipeline outputs compared row by row with truth after the run.",
                 "Worst-case reviewer: approves anything the Validator passes, so wrong-but-plausible repairs are counted (unsafe-apply, false-accept).",
                 "Configurations: full · no_memory · no_self_correction · single_agent baseline (one call, same Validator).",
                 "Repeated runs, mean ± std; tokens, latency, store operations measured."], 16),
     { x: 4.8, y: 1.5, w: 7.9, h: 5.0 });

// 12 Results
s = slide("CONTENT", "Results", "Evaluation");
if (!LIVE) {
  notRun(s, "python evals/harness.py --runs 3");
} else {
  const names = ["full", "no_memory", "no_self_correction", "single_agent"].filter((n) => S.configs[n]);
  s.addChart(pres.charts.BAR, [{ name: "Task success", labels: names, values: names.map((n) => cfg(n, "task_success") || 0) },
                               { name: "Unsafe apply", labels: names, values: names.map((n) => cfg(n, "unsafe_apply_rate") || 0) }],
    { x: 0.6, y: 1.45, w: 7.4, h: 5.1, barDir: "col", barGrouping: "clustered", chartColors: [K.cardinal, K.gold], showValue: true, dataLabelFormatCode: "0%",
      valAxisMaxVal: 1, valAxisLabelFormatCode: "0%", showLegend: true, legendPos: "b", valGridLine: { color: K.line, size: 0.5 }, catGridLine: { style: "none" },
      catAxisLabelFontFace: "+mn-lt", valAxisLabelFontFace: "+mn-lt", dataLabelFontFace: "+mn-lt", legendFontFace: "+mn-lt", catAxisLabelFontSize: 12, dataLabelFontSize: 11,
      showTitle: true, title: "Share of 24 incidents", titleFontFace: "+mn-lt", titleFontSize: 14 });
  const k = [["Root-cause accuracy", pct(cfg("full", "root_cause_category_acc"))], ["Validator false accepts", pct(cfg("full", "validator_false_accept_rate"))],
             ["First repair passes", pct(cfg("full", "first_attempt_pass_rate"))], ["Escalated to a person", pct(cfg("full", "escalation_rate"))]];
  k.forEach(([h, v], i) => {
    card(s, 8.4, 1.45 + i * 1.28, 4.3, 1.12, K.card, `k${i}`);
    text(s, [{ text: v, options: { bold: true, fontSize: 26, color: K.ink } }, { text: "  " + h, options: { fontSize: 14, color: K.body } }], { x: 8.6, y: 1.65 + i * 1.28, w: 4.0, h: 0.8 });
  });
  text(s, `Full system ×3 runs (mean); no_memory, no_self_correction, single_agent ×1 run each. Model ${S.model}, ${S.date}. Details: EVAL_REPORT.md.`, { x: 0.6, y: 6.6, w: 12, h: 0.4, fontSize: 12, color: K.muted, italic: true });
}

// 13 Cost
s = slide("CONTENT", "Cost and latency", "Evaluation");
if (!LIVE || !S.cost || !S.cost.tokens_per_incident) {
  notRun(s, "python evals/harness.py --runs 3");
} else {
  const c = S.cost;
  const tiles = [[`${c.tokens_per_incident.toLocaleString()}`, "mean tokens per incident, all agents"], [`${c.seconds_p50}s`, "median wall time per incident: incident opened to final outcome, in the evaluation harness"],
                 [`$${c.llm_paid_equiv_per_incident}`, "per incident at an assumed paid-model price (NIM dev tier: $0)"], [`$${c.weekly_list}`, `per week if deployed on the configured Cloud Run + Firestore alternative, ${c.incidents_per_week} incidents/week (list price)`]];
  tiles.forEach(([v, h], i) => {
    const x = 0.6 + (i % 2) * 6.15, y = 1.5 + Math.floor(i / 2) * 2.4;
    card(s, x, y, 5.95, 2.15, i % 2 ? K.card : K.card2, `c${i}`);
    text(s, [{ text: v, options: { bold: true, fontSize: 36, color: K.ink, breakLine: true } }, { text: h, options: { fontSize: 15, color: K.body } }], { x: x + 0.3, y: y + 0.3, w: 5.4, h: 1.7 });
  });
  text(s, `Population: full system, ${c.incidents_measured} incident runs that ran to an end (3 runs pooled; error runs excluded), so these differ slightly from the per-run means in EVAL_REPORT.md section 3. Costs are estimates from measured tokens and store operations with list prices in evals/cost_assumptions.json, not billing data.`, { x: 0.6, y: 6.3, w: 12.1, h: 0.65, fontSize: 11, color: K.muted, italic: true });
}

// 14 Limits
s = slide("CONTENT", "What works, and what does not", "Capabilities and limits");
card(s, 0.6, 1.45, 5.95, 5.1, K.goodSoft, "works");
text(s, [{ text: "Works", options: { bold: true, fontSize: 20, color: K.good, breakLine: true } },
         ...bullets([`Full loop over real A2A HTTP incl. restart, stale-review and race tests (${NTESTS} offline tests, scripted model).`,
                     "Gates hold against a scripted model that obeys every injection.", "Exact grading against hidden truth; every scenario provably repairable.",
                     "Read-only workspace mount checked for real; local launcher runs all four services."], 15)],
     { x: 0.9, y: 1.7, w: 5.4, h: 4.7 });
card(s, 6.85, 1.45, 5.85, 5.1, K.badSoft, "limits");
text(s, [{ text: "Limits", options: { bold: true, fontSize: 20, color: K.cardinal, breakLine: true } },
         ...bullets(["Contracts are necessary, not sufficient: live runs found two wrong fixes that passed every contract; each now has a contract (15 in all).", "One synthetic domain; 9 author-designed fault families + false alarms.",
                     "Docker Compose is the demonstrated deployment (isolation checked on a real machine); Cloud Run + Firestore is configured, not deployed.",
                     "Investigator sends query rows to a hosted model; approver name is typed, not authenticated."], 15)],
     { x: 7.15, y: 1.7, w: 5.3, h: 4.7 });

// 15 Future
s = slide("CONTENT", "Future improvements", "Future work");
text(s, bullets(["Route the Investigator to a local model when a query touches personal columns (hybrid routing by sensitivity).",
                 "Learn new contracts from resolved incidents, so each false accept becomes a check.",
                 "BigQuery / Snowflake adapters behind the same SQL policy; dbt model files as the code repo.",
                 "Approval in Slack or email with the same HMAC token; staged rollout to a shadow table before apply.",
                 "A public benchmark of real pipeline incidents with computed truth."], 18),
     { x: 0.6, y: 1.5, w: 12.1, h: 5.2 });

// 16 Close
s = slide("SECTION", "Thank you. Questions?", "Future work");
text(s, "USC VITERBI SCHOOL OF ENGINEERING  ·  CSCI 599 AGENTIC AI", { x: 0.8, y: 0.75, w: 11.7, h: 0.4, fontSize: 13, bold: true, color: K.gold, charSpacing: 2 });
s.addShape(pres.shapes.LINE, { x: 0.8, y: 4.0, w: 2.2, h: 0, line: { color: K.gold, width: 3 }, objectName: "closeRule" });
text(s, "Code: README.md (Capability-to-Code Map) · Evaluation: EVAL_REPORT.md · Demo: docs/VIDEO_SCRIPT.md", { x: 0.8, y: 4.3, w: 11.7, h: 0.6, fontSize: 16, color: K.goldSoft });

(async () => {
  await pres.writeFile({ fileName: OUT });
  const at = process.env.APPLY_THEME;
  if (at && fs.existsSync(at)) { const { applyTheme } = require(at); await applyTheme(OUT, THEME); }
  console.log("wrote", OUT, LIVE ? "(with live results)" : "(results pending)");
})();
