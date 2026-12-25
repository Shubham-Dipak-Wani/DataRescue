"""Durable state for DataRescue. Nothing that matters lives only in a process.

  Backend          get/set/incr/list/delete over documents. FirestoreBackend in the cloud, FileBackend on a durable volume,
                   MemoryBackend for unit tests only.
  IncidentStore    incident records: status, diagnosis, every repair attempt, validation reports, approvals, audit timeline.
  IncidentMemory   long-term memory: postmortems of verified, approved incidents, recalled for new incidents.
  DurableSaver     LangGraph checkpointer that writes each thread through to the Backend, so an approval interrupt raised by one
                   process can be resumed by another after a restart or a redeploy.
"""
from __future__ import annotations

import base64
import json
import os
import re
import tempfile
import threading
import time
import uuid
import zlib
from typing import Protocol

from langgraph.checkpoint.memory import InMemorySaver
from rank_bm25 import BM25Plus

from .guardrails import scan_text


# ------------------------------------------------------------------ backends
class Backend(Protocol):
    def get(self, collection: str, doc_id: str) -> dict | None: ...
    def set(self, collection: str, doc_id: str, data: dict) -> None: ...
    def incr(self, collection: str, doc_id: str, field: str) -> int: ...
    def list_ids(self, collection: str) -> list[str]: ...
    def delete(self, collection: str, doc_id: str) -> None: ...
    def create_if_absent(self, collection: str, doc_id: str, data: dict) -> bool: ...


class MemoryBackend:
    def __init__(self):
        self.d: dict[tuple[str, str], dict] = {}
        self._lock = threading.Lock()

    def get(self, collection, doc_id):
        v = self.d.get((collection, doc_id))
        return json.loads(json.dumps(v)) if v is not None else None

    def set(self, collection, doc_id, data):
        self.d[(collection, doc_id)] = json.loads(json.dumps(data))

    def incr(self, collection, doc_id, field):
        with self._lock:
            cur = self.d.setdefault((collection, doc_id), {})
            cur[field] = int(cur.get(field, 0)) + 1
            return cur[field]

    def list_ids(self, collection):
        return sorted(i for (c, i) in self.d if c == collection)

    def delete(self, collection, doc_id):
        self.d.pop((collection, doc_id), None)

    def create_if_absent(self, collection, doc_id, data):
        with self._lock:
            if (collection, doc_id) in self.d:
                return False
            self.d[(collection, doc_id)] = json.loads(json.dumps(data))
            return True


class FileBackend:
    """One JSON file per document under root/collection/. Atomic replace; safe across process restarts."""

    def __init__(self, root: str):
        self.root = root
        self._lock = threading.Lock()

    def _path(self, collection, doc_id):
        safe = "".join(ch if ch.isalnum() or ch in "-_.:" else "_" for ch in doc_id)
        return os.path.join(self.root, collection, safe + ".json")

    def get(self, collection, doc_id):
        try:
            with open(self._path(collection, doc_id), encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def set(self, collection, doc_id, data):
        p = self._path(collection, doc_id)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=os.path.dirname(p), suffix=".tmp")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, p)

    def incr(self, collection, doc_id, field):
        with self._lock:
            cur = self.get(collection, doc_id) or {}
            cur[field] = int(cur.get(field, 0)) + 1
            self.set(collection, doc_id, cur)
            return cur[field]

    def delete(self, collection, doc_id):
        try:
            os.remove(self._path(collection, doc_id))
        except FileNotFoundError:
            pass

    def create_if_absent(self, collection, doc_id, data):
        p = self._path(collection, doc_id)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        try:
            fd = os.open(p, os.O_CREAT | os.O_EXCL | os.O_WRONLY)       # atomic across processes on one filesystem
        except FileExistsError:
            return False
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        return True

    def list_ids(self, collection):
        d = os.path.join(self.root, collection)
        return sorted(f[:-5] for f in os.listdir(d) if f.endswith(".json")) if os.path.isdir(d) else []


class FirestoreBackend:
    """Firestore documents: collection/doc_id. Requires Application Default Credentials (Cloud Run service account)."""

    def __init__(self, project: str, client=None):
        if client is None:
            from google.cloud import firestore  # imported lazily so unit tests do not need credentials
            client = firestore.Client(project=project)
        self.client = client
        self._firestore_mod = None

    def _ref(self, collection, doc_id):
        return self.client.collection(collection).document(doc_id)

    def get(self, collection, doc_id):
        snap = self._ref(collection, doc_id).get()
        return snap.to_dict() if snap.exists else None

    def set(self, collection, doc_id, data):
        self._ref(collection, doc_id).set(data)

    def incr(self, collection, doc_id, field):
        from google.cloud import firestore
        ref = self._ref(collection, doc_id)
        ref.set({field: firestore.Increment(1)}, merge=True)
        return int(ref.get().to_dict().get(field, 0))

    def list_ids(self, collection):
        return sorted(d.id for d in self.client.collection(collection).stream())

    def delete(self, collection, doc_id):
        self._ref(collection, doc_id).delete()

    def create_if_absent(self, collection, doc_id, data):
        from google.api_core.exceptions import AlreadyExists
        try:
            self._ref(collection, doc_id).create(data)                   # atomic server-side precondition
            return True
        except AlreadyExists:
            return False


def make_backend(kind: str | None = None, root: str | None = None, project: str | None = None) -> Backend:
    kind = kind or os.getenv("DR_STORE", "file")
    if kind == "firestore":
        return FirestoreBackend(project or os.getenv("DR_FIRESTORE_PROJECT", ""))
    if kind == "memory":
        return MemoryBackend()
    return FileBackend(root or os.getenv("DR_STORE_DIR") or os.path.join(os.getenv("DR_DATA_DIR", "./var"), "store"))


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


class Busy(Exception):
    pass


class Leases:
    """Mutual exclusion across threads AND processes/instances, built on the backend's atomic create_if_absent.
    A lease has an owner token and an expiry; an expired lease can be taken over (delete, then atomic create)."""

    COLLECTION = "leases"

    def __init__(self, backend: Backend):
        self.b = backend
        self.owner = uuid.uuid4().hex

    def acquire(self, key: str, ttl: float = 1800.0) -> str:
        token = f"{self.owner}:{uuid.uuid4().hex[:8]}"
        doc_id = key.replace("/", "_")
        rec = {"token": token, "expires": time.time() + ttl, "acquired": _now()}
        if self.b.create_if_absent(self.COLLECTION, doc_id, rec):
            return token
        cur = self.b.get(self.COLLECTION, doc_id)
        if cur and float(cur.get("expires", 0)) < time.time():
            self.b.delete(self.COLLECTION, doc_id)
            if self.b.create_if_absent(self.COLLECTION, doc_id, rec):
                return token
        raise Busy(f"{key} is being processed by another request")

    def release(self, key: str, token: str) -> None:
        doc_id = key.replace("/", "_")
        cur = self.b.get(self.COLLECTION, doc_id)
        if cur and cur.get("token") == token:
            self.b.delete(self.COLLECTION, doc_id)

    def hold(self, key: str, ttl: float = 1800.0):
        leases = self

        class _Ctx:
            def __enter__(self):
                self.t = leases.acquire(key, ttl)
                return self

            def __exit__(self, *exc):
                leases.release(key, self.t)
                return False
        return _Ctx()


# ------------------------------------------------------------------ incidents
class IncidentStore:
    def __init__(self, backend: Backend):
        self.b = backend
        self._lock = threading.RLock()

    def create(self, workspace: str, title: str, failing: list[dict], window_start: str | None, scenario: str | None = None) -> dict:
        iid = "inc-" + time.strftime("%m%d-%H%M%S", time.gmtime()) + "-" + uuid.uuid4().hex[:4]
        rec = {"id": iid, "workspace": workspace, "title": title, "created": _now(), "status": "open", "failing": failing,
               "window_start": window_start, "scenario": scenario, "diagnoses": [], "attempts": [], "approval": None,
               "result": None, "memory_used": [], "timeline": [], "metrics": {}}
        self.b.set("incidents", iid, rec)
        return rec

    def get(self, iid: str) -> dict | None:
        return self.b.get("incidents", iid)

    def update(self, iid: str, **fields) -> dict:
        with self._lock:
            rec = self.get(iid)
            if rec is None:
                raise KeyError(iid)
            rec.update(fields)
            self.b.set("incidents", iid, rec)
            return rec

    def append(self, iid: str, key: str, item) -> dict:
        with self._lock:
            rec = self.get(iid)
            rec.setdefault(key, []).append(item)
            self.b.set("incidents", iid, rec)
            return rec

    def event(self, iid: str, kind: str, **detail) -> None:
        self.append(iid, "timeline", {"ts": _now(), "kind": kind, **detail})

    def list(self) -> list[dict]:
        out = [self.get(i) for i in self.b.list_ids("incidents")]
        return sorted([r for r in out if r], key=lambda r: r["created"], reverse=True)


# ------------------------------------------------------------------ long-term memory
class IncidentMemory:
    """Postmortems of incidents that were diagnosed, approved, applied and verified. Only those are written (a guess or a
    rejected repair never becomes a memory). Text is scanned on write and fenced as untrusted when recalled."""

    COLLECTION = "memory"

    def __init__(self, backend: Backend, scan_on_recall: bool = True):
        self.b = backend
        self.scan_on_recall = scan_on_recall
        self.quarantined: list[dict] = []

    def write(self, incident: dict, diagnosis: dict, patch: dict) -> dict | None:
        text = incident["title"] + "\n" + diagnosis.get("root_cause", "") + "\n" + patch.get("rationale", "")
        sc = scan_text(text + json.dumps(patch.get("steps", {})))
        if sc.flags:      # never memorize instruction-like text
            return None
        rec = {"incident_id": incident["id"], "written": _now(), "contracts": sorted(c["id"] for c in incident["failing"]),
               "title": incident["title"], "cause_category": diagnosis.get("cause_category"), "step": diagnosis.get("step"),
               "root_cause": diagnosis.get("root_cause", "")[:800], "fix_summary": patch.get("rationale", "")[:600],
               "patch": {k: v[:2500] for k, v in patch.get("steps", {}).items()}}
        self.b.set(self.COLLECTION, incident["id"], rec)
        return rec

    def all(self) -> list[dict]:
        return [r for r in (self.b.get(self.COLLECTION, i) for i in self.b.list_ids(self.COLLECTION)) if r]

    def corpus(self, limit: int = 50) -> list[dict]:
        """All memories that pass the recall-time scan, for the Investigator's memory tool."""
        out = []
        for r in self.all():
            sc = scan_text(json.dumps({k: r.get(k) for k in ("title", "root_cause", "fix_summary", "patch")}))
            if sc.flags and self.scan_on_recall:
                self.quarantined.append({"incident_id": r.get("incident_id"), "flags": sc.flags})
                continue
            out.append({k: r.get(k) for k in ("incident_id", "title", "cause_category", "step", "root_cause", "fix_summary")})
        return sorted(out, key=lambda r: r["incident_id"], reverse=True)[:limit]

    def recall(self, incident: dict, k: int = 2, min_score: float = 0.25) -> list[dict]:
        recs = [r for r in self.all() if r["incident_id"] != incident["id"]]
        if self.scan_on_recall:   # defence in depth: a record planted directly in the store skipped the write-time scan
            clean = []
            for r in recs:
                sc = scan_text(json.dumps({k: r.get(k) for k in ("title", "root_cause", "fix_summary", "patch")}))
                if sc.flags:
                    self.quarantined.append({"incident_id": r.get("incident_id"), "flags": sc.flags})
                else:
                    clean.append(r)
            recs = clean
        if not recs:
            return []
        cur = {c["id"] for c in incident["failing"]}
        q = _tok(incident["title"] + " " + " ".join(c["id"] + " " + c.get("detail", "") for c in incident["failing"]))
        docs = [_tok(r["title"] + " " + r["root_cause"] + " " + " ".join(r["contracts"])) for r in recs]
        bm = list(BM25Plus(docs).get_scores(q)) if q else [0.0] * len(recs)
        top = max(bm) or 1.0
        scored = []
        for r, s in zip(recs, bm):
            jac = len(cur & set(r["contracts"])) / max(1, len(cur | set(r["contracts"])))
            score = 0.6 * jac + 0.4 * (s / top)
            if score >= min_score:
                scored.append((round(score, 3), r))
        scored.sort(key=lambda x: x[0], reverse=True)
        return [{**r, "similarity": s} for s, r in scored[:k]]


def _tok(s: str) -> list[str]:
    return re.findall(r"[a-z0-9_]+", s.lower())


# ------------------------------------------------------------------ durable LangGraph checkpointer
def _enc(t: tuple[str, bytes]) -> list:
    return [t[0], base64.b64encode(t[1]).decode()]


def _dec(v: list) -> tuple[str, bytes]:
    return (v[0], base64.b64decode(v[1]))


class DurableSaver(InMemorySaver):
    """InMemorySaver as a read cache, with write-through persistence of each thread to a Backend.

    One document per thread (here, per case). A new process reloads the thread on first access, which is what lets
    an interrupt() raised in one process be resumed by Command(resume=...) in another, after a restart or redeploy.
    Graph state stays small by design (documents live in CaseStore), so a thread document stays far below
    Firestore's 1 MiB limit; _flush raises a clear error instead of failing silently if it ever does not.
    """

    COLLECTION = "checkpoints"
    MAX_DOC_BYTES = 900_000

    def __init__(self, backend: Backend, **kw):
        super().__init__(**kw)
        self._backend = backend
        self._loaded: set[str] = set()

    # --- persistence
    def _ensure_loaded(self, thread_id: str) -> None:
        if thread_id in self._loaded:
            return
        self._loaded.add(thread_id)
        doc = self._backend.get(self.COLLECTION, thread_id)
        if not doc:
            return
        data = json.loads(zlib.decompress(base64.b64decode(doc["payload"])))
        for ns, cid, c, m, parent in data["storage"]:
            self.storage[thread_id][ns][cid] = (_dec(c), _dec(m), parent)
        for ns, cid, task, idx, task2, channel, typed, path in data["writes"]:
            self.writes[(thread_id, ns, cid)][(task, idx)] = (task2, channel, _dec(typed), path)
        for ns, ch, ver, typed in data["blobs"]:
            self.blobs[(thread_id, ns, ch, ver)] = _dec(typed)

    def _flush(self, thread_id: str) -> None:
        storage = [[ns, cid, _enc(c), _enc(m), parent]
                   for ns, d in self.storage.get(thread_id, {}).items() for cid, (c, m, parent) in d.items()]
        writes = [[k[1], k[2], ik[0], ik[1], v[0], v[1], _enc(v[2]), v[3]]
                  for k, inner in self.writes.items() if k[0] == thread_id for ik, v in inner.items()]
        blobs = [[k[1], k[2], k[3], _enc(v)] for k, v in self.blobs.items() if k[0] == thread_id]
        payload = base64.b64encode(zlib.compress(json.dumps({"storage": storage, "writes": writes, "blobs": blobs}).encode())).decode()
        if len(payload) > self.MAX_DOC_BYTES:
            raise RuntimeError(f"checkpoint for thread {thread_id} is {len(payload)} bytes; keep large data in CaseStore, not graph state")
        self._backend.set(self.COLLECTION, thread_id, {"v": 1, "updated": _now(), "payload": payload})

    # --- hooks
    def get_tuple(self, config):
        self._ensure_loaded(config["configurable"]["thread_id"])
        return super().get_tuple(config)

    def list(self, config, **kw):
        if config:
            self._ensure_loaded(config["configurable"]["thread_id"])
        return super().list(config, **kw)

    def put(self, config, checkpoint, metadata, new_versions):
        tid = config["configurable"]["thread_id"]
        self._ensure_loaded(tid)
        out = super().put(config, checkpoint, metadata, new_versions)
        self._flush(tid)
        return out

    def put_writes(self, config, writes, task_id, task_path=""):
        tid = config["configurable"]["thread_id"]
        self._ensure_loaded(tid)
        super().put_writes(config, writes, task_id, task_path)
        self._flush(tid)

    def delete_thread(self, thread_id):
        super().delete_thread(thread_id)
        self._backend.set(self.COLLECTION, thread_id, {"v": 1, "updated": _now(), "payload": base64.b64encode(zlib.compress(b'{"storage":[],"writes":[],"blobs":[]}')).decode()})
