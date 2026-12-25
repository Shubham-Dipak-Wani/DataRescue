"""Durable workspace snapshots and rollback backups in a GCS bucket (Cloud Run has no durable disk; DuckDB needs random writes).

Layout in the bucket:
  cas/<sha256>                         immutable file contents, written once (create-only), never overwritten
  workspaces/<ws_id>/manifest.json     the pointer: {"files": {relpath: sha256}}; replaced only with an if-generation-match precondition
  backups/<name>/manifest.json         rollback backups: create-only manifests over the same immutable contents

Why this is atomic: a writer uploads all new contents first (they are invisible until referenced), then commits the manifest with a
generation precondition. A reader reads one manifest generation and fetches exactly the hashes it names, verifying each. So a reader
sees a complete old snapshot or a complete new one, never a mixture; a failed upload leaves the old manifest valid; two writers cannot
both commit from the same base. pull() builds the new copy in a staging directory and swaps it in only after every file verified.
With DR_WORKSPACE_BUCKET unset (local runs, tests) everything is a no-op.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile

MANIFEST = "_manifest.json"


class SyncConflict(Exception):
    pass


class IntegrityError(Exception):
    pass


def _sha(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _files(root: str) -> dict[str, str]:
    out = {}
    for d, _, fs in os.walk(root):
        for f in fs:
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root).replace(os.sep, "/")
            if rel == MANIFEST or rel.endswith((".wal", ".tmp")) or rel.split("/")[0].startswith("."):
                continue
            out[rel] = _sha(p)
    return out


class WorkspaceSync:
    def __init__(self, bucket: str | None = None, client=None):
        self.bucket_name = bucket if bucket is not None else os.getenv("DR_WORKSPACE_BUCKET", "")
        self._client = client
        self._bucket = None

    @property
    def enabled(self) -> bool:
        return bool(self.bucket_name)

    def bucket(self):
        if self._bucket is None:
            if self._client is None:
                from google.cloud import storage
                self._client = storage.Client()
            self._bucket = self._client.bucket(self.bucket_name)
        return self._bucket

    # ------------------------------------------------------------ content store
    def _put_content(self, path: str, digest: str) -> None:
        blob = self.bucket().blob(f"cas/{digest}")
        if blob.exists():
            return
        try:
            blob.upload_from_filename(path, if_generation_match=0)       # create-only: contents are immutable
        except Exception as e:  # noqa: BLE001  PreconditionFailed means another writer stored the same bytes: fine
            if "412" not in str(e) and "Precondition" not in type(e).__name__ + str(e):
                raise

    def _get_content(self, digest: str, dest: str) -> None:
        self.bucket().blob(f"cas/{digest}").download_to_filename(dest)
        if _sha(dest) != digest:
            raise IntegrityError(f"content {digest[:12]} failed hash verification")

    def _read_manifest(self, name: str):
        blob = self.bucket().blob(name)
        if not blob.exists():
            return None, 0
        blob.reload()
        gen = blob.generation
        data = json.loads(blob.download_as_bytes(if_generation_match=gen))       # exactly the generation we looked at
        return data, gen

    # ------------------------------------------------------------ workspaces
    def _local_gen(self, root: str):
        try:
            return json.load(open(os.path.join(root, MANIFEST)))["generation"]
        except (FileNotFoundError, KeyError, json.JSONDecodeError):
            return None

    def pull(self, ws_id: str, root: str) -> bool:
        """Make root an exact copy of the committed snapshot. Returns True if it changed."""
        if not self.enabled:
            return False
        manifest, gen = self._read_manifest(f"workspaces/{ws_id}/manifest.json")
        if manifest is None:
            return False
        if self._local_gen(root) == gen and os.path.isdir(root):
            return False
        parent = os.path.dirname(os.path.abspath(root))
        os.makedirs(parent, exist_ok=True)
        stage = tempfile.mkdtemp(prefix=f".{os.path.basename(root)}-stage-", dir=parent)
        try:
            local = _files(root) if os.path.isdir(root) else {}
            for rel, digest in manifest["files"].items():
                dest = os.path.join(stage, rel)
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                if local.get(rel) == digest:
                    shutil.copy2(os.path.join(root, rel), dest)          # unchanged: reuse the verified local bytes
                else:
                    self._get_content(digest, dest)
            with open(os.path.join(stage, MANIFEST), "w") as f:
                json.dump({"generation": gen, "files": manifest["files"]}, f)
            old = root + ".old"
            shutil.rmtree(old, ignore_errors=True)
            if os.path.isdir(root):
                os.rename(root, old)
            os.rename(stage, root)                                       # files removed from the manifest are gone with the old dir
            shutil.rmtree(old, ignore_errors=True)
            return True
        except Exception:
            shutil.rmtree(stage, ignore_errors=True)
            raise

    def push(self, ws_id: str, root: str) -> int:
        """Commit root as the new snapshot. Raises SyncConflict if someone committed since our base generation."""
        if not self.enabled:
            return 0
        cur = _files(root)
        name = f"workspaces/{ws_id}/manifest.json"
        remote, gen = self._read_manifest(name)
        base = self._local_gen(root)
        if remote is not None and base is not None and base != gen:
            raise SyncConflict(f"workspace {ws_id} changed remotely (generation {gen}, ours {base}); pull and re-validate")
        n = 0
        for rel, digest in cur.items():
            if (remote or {}).get("files", {}).get(rel) != digest:
                self._put_content(os.path.join(root, rel), digest)
                n += 1
        blob = self.bucket().blob(name)
        try:
            blob.upload_from_string(json.dumps({"files": cur}), if_generation_match=gen)   # commit point
        except Exception as e:  # noqa: BLE001
            raise SyncConflict(f"manifest commit refused: {e}") from e
        blob.reload()
        with open(os.path.join(root, MANIFEST), "w") as f:
            json.dump({"generation": blob.generation, "files": cur}, f)
        return n

    # ------------------------------------------------------------ rollback backups
    def backup(self, name: str, local_dir: str) -> dict:
        """Store an immutable backup of local_dir. Returns a reference to keep in the incident record."""
        files = _files(local_dir)
        if not self.enabled:
            return {"kind": "local", "path": os.path.abspath(local_dir), "files": files}
        for rel, digest in files.items():
            self._put_content(os.path.join(local_dir, rel), digest)
        blob = self.bucket().blob(f"backups/{name}/manifest.json")
        blob.upload_from_string(json.dumps({"files": files}), if_generation_match=0)        # a backup is never overwritten
        blob.reload()
        return {"kind": "gcs", "bucket": self.bucket_name, "manifest": f"backups/{name}/manifest.json", "generation": blob.generation, "files": files}

    def restore(self, ref: dict, dest: str) -> None:
        """Recreate a backup exactly (hash-verified) into dest."""
        os.makedirs(dest, exist_ok=True)
        if ref["kind"] == "local":
            for rel, digest in ref["files"].items():
                src = os.path.join(ref["path"], rel)
                if _sha(src) != digest:
                    raise IntegrityError(f"local backup file {rel} changed")
                os.makedirs(os.path.dirname(os.path.join(dest, rel)), exist_ok=True)
                shutil.copy2(src, os.path.join(dest, rel))
            return
        for rel, digest in ref["files"].items():
            p = os.path.join(dest, rel)
            os.makedirs(os.path.dirname(p), exist_ok=True)
            self._get_content(digest, p)
