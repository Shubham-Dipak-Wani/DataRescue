import os, sys
ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.join(ROOT, "evals"))
sys.path.insert(0, ROOT)
os.environ.setdefault("DR_APPROVAL_SECRET", "test-secret-0123456789abcdef")
os.environ.setdefault("DR_AGENT_TOKEN", "test-agent-token-0123456789")
