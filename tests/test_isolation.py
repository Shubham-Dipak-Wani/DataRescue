"""Local launcher gives each process only the secrets its role needs (audit P1-1)."""
from datarescue.launch import role_env

BASE = {"NVIDIA_API_KEY": "k", "DR_APPROVAL_SECRET": "s", "DR_ACCESS_TOKEN": "a", "DR_AGENT_TOKEN": "t", "PATH": "/bin"}


def test_role_environments():
    assert set(role_env("console", BASE)) >= {"DR_APPROVAL_SECRET", "DR_ACCESS_TOKEN", "DR_AGENT_TOKEN"} and "NVIDIA_API_KEY" not in role_env("console", BASE)
    for r in ("investigator", "repairer"):
        e = role_env(r, BASE)
        assert "NVIDIA_API_KEY" in e and "DR_APPROVAL_SECRET" not in e and "DR_ACCESS_TOKEN" not in e
    v = role_env("validator", BASE)
    assert "NVIDIA_API_KEY" not in v and "DR_APPROVAL_SECRET" not in v and v["DR_AGENT_TOKEN"] == "t" and v["PATH"] == "/bin"
