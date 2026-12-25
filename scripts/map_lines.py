#!/usr/bin/env python3
"""Print line ranges for the README Capability-to-Code Map. Run after editing code; --check fails if the README is stale."""
import ast, os, re, sys
ROOT = os.path.join(os.path.dirname(__file__), "..")
ITEMS = {
    "investigate": ("src/datarescue/agents/investigator.py", "investigate"), "Tools": ("src/datarescue/agents/investigator.py", "Tools"),
    "verify_evidence": ("src/datarescue/knowledge.py", "verify_evidence"), "KnowledgeBase": ("src/datarescue/knowledge.py", "KnowledgeBase"),
    "repair": ("src/datarescue/agents/repairer.py", "repair"), "validate": ("src/datarescue/agents/validator.py", "validate"),
    "build_agent_app": ("src/datarescue/agents/a2a_common.py", "build_agent_app"), "acall": ("src/datarescue/agents/a2a_common.py", "acall"),
    "services": ("src/datarescue/agents/services.py", "investigator_app"), "Coordinator": ("src/datarescue/coordinator.py", "Coordinator"),
    "_build": ("src/datarescue/coordinator.py", "_build"), "human_review": ("src/datarescue/coordinator.py", "human_review"),
    "apply": ("src/datarescue/coordinator.py", "apply"), "repair_node": ("src/datarescue/coordinator.py", "repair"),
    "investigate_node": ("src/datarescue/coordinator.py", "investigate"), "recall_node": ("src/datarescue/coordinator.py", "recall"),
    "remember": ("src/datarescue/coordinator.py", "remember"), "approve": ("src/datarescue/coordinator.py", "approve"),
    "IncidentMemory": ("src/datarescue/memory.py", "IncidentMemory"), "IncidentStore": ("src/datarescue/memory.py", "IncidentStore"),
    "DurableSaver": ("src/datarescue/memory.py", "DurableSaver"), "FirestoreBackend": ("src/datarescue/memory.py", "FirestoreBackend"), "FileBackend": ("src/datarescue/memory.py", "FileBackend"),
    "WorkspaceSync": ("src/datarescue/warehouse/sync.py", "WorkspaceSync"), "check": ("src/datarescue/warehouse/sqlpolicy.py", "check"),
    "scan_text": ("src/datarescue/guardrails.py", "scan_text"), "scan_rows": ("src/datarescue/guardrails.py", "scan_rows"),
    "fence": ("src/datarescue/guardrails.py", "fence"), "check_patch": ("src/datarescue/guardrails.py", "check_patch"),
    "ApprovalGate": ("src/datarescue/guardrails.py", "ApprovalGate"), "TokenBudget": ("src/datarescue/guardrails.py", "TokenBudget"),
    "run_contracts": ("src/datarescue/warehouse/contracts.py", "run_contracts"), "check_one": ("src/datarescue/warehouse/contracts.py", "check_one"),
    "web_create_app": ("src/datarescue/web.py", "create_app"), "safe_path": ("src/datarescue/knowledge.py", "safe_path"),
    "harness_grade": ("evals/harness.py", "grade"), "harness_aggregate": ("evals/harness.py", "aggregate"), "run_config": ("evals/harness.py", "run_config"),
    "run_attack": ("evals/attacks.py", "run_attack"), "compare_to_truth": ("evals/grading.py", "compare_to_truth"), "suite": ("src/datarescue/warehouse/faults.py", "suite"),
    "build": ("src/datarescue/warehouse/faults.py", "build"), "run_baseline": ("evals/baseline.py", "run_baseline"),
    "workspace_root": ("src/datarescue/agents/a2a_common.py", "workspace_root"), "decide": ("src/datarescue/coordinator.py", "decide"),
    "Leases": ("src/datarescue/memory.py", "Leases"), "_BearerAuth": ("src/datarescue/agents/a2a_common.py", "_BearerAuth"),
}


def spans():
    out = {}
    for key, (path, name) in ITEMS.items():
        tree = ast.parse(open(os.path.join(ROOT, path)).read())
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and n.name == name:
                out[key] = (path, n.lineno, n.end_lineno)
                break
    return out


if __name__ == "__main__":
    for k, (p, a, b) in spans().items():
        print(f"{k:<18} {p} L{a}-L{b}")
