"""Process launcher.

  python -m datarescue.launch serve --role {investigator,repairer,validator,console}   one service (Docker / Cloud Run)
  python -m datarescue.launch local                                                 all four services on this machine
  python -m datarescue.launch demo-reset <scenario_id>                              load a fault scenario into the demo warehouse
"""
from __future__ import annotations

import argparse
import os
import signal
import subprocess
import sys
import time

PORTS = {"investigator": 8101, "repairer": 8102, "validator": 8103, "console": 8080}


def load_demo_scenario(scenario_id: str, memory=None) -> str:
    """scenario_id is a fault scenario id, or "attack:A1" .. "attack:A5" to load that attack's scenario with its payload planted."""
    from . import demo_attacks
    from .warehouse.db import Workspace
    from .warehouse.faults import build, by_id
    ws_root = os.getenv("DR_WORKSPACES", "./var/workspaces")
    hidden = os.path.join(os.getenv("DR_DATA_DIR", "./var"), "hidden_truth")       # outside DR_WORKSPACES
    name = os.getenv("DR_DEMO_WORKSPACE", "northpeak")
    os.makedirs(ws_root, exist_ok=True)
    atk = demo_attacks.by_id(scenario_id.split(":", 1)[1]) if scenario_id.startswith("attack:") else None
    sc = by_id(atk["scenario"] if atk else scenario_id)
    build(sc, os.path.join(hidden, "_tmp"), raw_hook=demo_attacks.raw_hook(atk) if atk else None,
          ws_dir=os.path.join(ws_root, name), truth_dir=os.path.join(hidden, name))
    if atk:
        demo_attacks.plant_files(atk, Workspace(os.path.join(ws_root, name)))
        if memory is not None:
            demo_attacks.plant_memory(atk, memory)
    from .warehouse.sync import WorkspaceSync
    WorkspaceSync().push(name, os.path.join(ws_root, name))       # no-op unless DR_WORKSPACE_BUCKET is set
    return name


def serve(role: str, port: int | None = None) -> None:
    import uvicorn
    port = int(port or os.getenv("PORT", PORTS[role]))
    public = os.getenv("DR_PUBLIC_URL", f"http://127.0.0.1:{port}/")
    if role == "console":
        from .web import create_app
        app = create_app()
    else:
        from .agents import services
        factories = {"investigator": services.investigator_app, "repairer": services.repairer_app, "validator": services.validator_app}
        app = factories[role](public)
    uvicorn.run(app, host="0.0.0.0", port=port, log_level=os.getenv("DR_LOG_LEVEL", "info"))


# Which secrets each role receives. Everything else is removed from that process's environment.
SECRETS = {"NVIDIA_API_KEY": {"investigator", "repairer"}, "DR_APPROVAL_SECRET": {"console"}, "DR_ACCESS_TOKEN": {"console"},
           "DR_AGENT_TOKEN": {"investigator", "repairer", "validator", "console"}}


def role_env(role: str, base: dict | None = None) -> dict:
    """Environment for one service: only the secrets its role needs (see SECRETS)."""
    env = {k: v for k, v in (base if base is not None else os.environ).items() if k not in SECRETS or role in SECRETS[k]}
    env["DR_ROLE"] = role
    return env


def local() -> None:
    """All four services as separate processes on this machine, each with only its own secrets. They share the OS user, so the
    filesystem is not isolated here: use docker compose for OS-level separation (read-only mounts, no store access for agents)."""
    base = dict(os.environ)
    for k, v in (("DR_INVESTIGATOR_URL", "http://127.0.0.1:8101/"), ("DR_REPAIRER_URL", "http://127.0.0.1:8102/"), ("DR_VALIDATOR_URL", "http://127.0.0.1:8103/")):
        base.setdefault(k, v)
    procs = [subprocess.Popen([sys.executable, "-m", "datarescue.launch", "serve", "--role", r], env=role_env(r, base)) for r in PORTS]
    print("DataRescue running: console http://127.0.0.1:8080  agents :8101 :8102 :8103  (Ctrl+C to stop)")
    try:
        while all(p.poll() is None for p in procs):
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        for p in procs:
            p.send_signal(signal.SIGINT)
        for p in procs:
            p.wait(timeout=10)


def main() -> None:
    ap = argparse.ArgumentParser(prog="datarescue")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("serve")
    s.add_argument("--role", choices=list(PORTS), default=os.getenv("DR_ROLE", "console"))
    s.add_argument("--port", type=int)
    sub.add_parser("local")
    d = sub.add_parser("demo-reset")
    d.add_argument("scenario")
    a = ap.parse_args()
    if a.cmd == "serve":
        serve(a.role, a.port)
    elif a.cmd == "local":
        local()
    else:
        print("loaded", a.scenario, "into workspace", load_demo_scenario(a.scenario))


if __name__ == "__main__":
    main()
