#!/usr/bin/env python3
"""Restore a workspace to its state before an incident's repair, from the durable backup referenced in the incident record.

    python scripts/rollback.py <incident_id>            # uses DR_STORE / DR_WORKSPACES / DR_WORKSPACE_BUCKET like the services

Works after a restart or redeploy: the backup reference lives in the store (Firestore in the cloud) and the bytes live in the bucket
(or on the durable local volume). Every restored file is verified against its sha256. The restored workspace is committed as a new
snapshot, and the incident is marked rolled back by an operator.
"""
import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
from datarescue.memory import IncidentStore, make_backend  # noqa: E402
from datarescue.warehouse.sync import WorkspaceSync  # noqa: E402


def main(iid: str, store=None, sync=None, ws_root=None) -> None:
    store = store or IncidentStore(make_backend())
    rec = store.get(iid)
    if not rec or not rec.get("rollback"):
        sys.exit(f"no rollback reference for {iid}")
    rb = rec["rollback"]
    ref = dict(rb["backup"], files=rb["backup_files"])
    sync = sync or WorkspaceSync()
    root = os.path.join(ws_root or os.path.realpath(os.getenv("DR_WORKSPACES", "./var/workspaces")), rec["workspace"])
    stage = tempfile.mkdtemp(prefix="dr-restore-")
    sync.restore(ref, stage)                         # hash-verified
    for rel in rb["backup_files"]:
        dest = os.path.join(root, rel)
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        os.replace(os.path.join(stage, rel), dest)
    if sync.enabled:
        manifest = os.path.join(root, "_manifest.json")
        if os.path.exists(manifest):
            os.remove(manifest)                      # operator restore overrides the newer snapshot deliberately
        sync.push(rec["workspace"], root)
    store.update(iid, status="rolled_back", result={**(rec.get("result") or {}), "outcome": "rolled_back_by_operator"})
    store.event(iid, "rollback", by="operator", files=len(rb["backup_files"]))
    print(f"restored {len(rb['backup_files'])} files of {rec['workspace']} to the state before {iid}")


if __name__ == "__main__":
    main(sys.argv[1])
