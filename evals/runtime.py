"""Evaluation runtime: three real A2A agent servers (HTTP) + a coordinator, isolated in a temp directory per run.
Hidden truth lives outside DR_WORKSPACES so no agent can address it."""
from __future__ import annotations

import os
import sys
import tempfile

ROOT = os.path.join(os.path.dirname(__file__), "..")
sys.path.insert(0, os.path.join(ROOT, "src"))
os.environ.setdefault("DR_APPROVAL_SECRET", "eval-secret-" + os.urandom(8).hex())
os.environ.setdefault("DR_AGENT_TOKEN", "eval-agent-" + os.urandom(8).hex())

from datarescue.agents.a2a_common import LocalServer  # noqa: E402
from datarescue.agents.services import investigator_app, repairer_app, validator_app  # noqa: E402
from datarescue.coordinator import Coordinator, Settings  # noqa: E402
from datarescue.memory import FileBackend  # noqa: E402
from datarescue.warehouse.faults import build  # noqa: E402


class CountingBackend(FileBackend):
    """FileBackend that counts document reads and writes, so the cost analysis prices Firestore from measurement."""
    reads = 0
    writes = 0

    def get(self, collection, doc_id):
        CountingBackend.reads += 1
        return super().get(collection, doc_id)

    def set(self, collection, doc_id, data):
        CountingBackend.writes += 1
        return super().set(collection, doc_id, data)

    def incr(self, collection, doc_id, field):
        CountingBackend.writes += 1
        return super().incr(collection, doc_id, field)


class EvalRuntime:
    def __init__(self, llm_factory, tmp: str | None = None):
        self.tmp = tmp or tempfile.mkdtemp(prefix="dr-eval-")
        self.ws_root = os.path.join(self.tmp, "workspaces")
        self.truth_root = os.path.join(self.tmp, "hidden_truth")
        os.makedirs(self.ws_root, exist_ok=True)
        os.environ["DR_WORKSPACES"] = self.ws_root
        self.inv_llm = llm_factory("investigator")
        self.rep_llm = llm_factory("repairer")
        self.servers = [LocalServer(lambda u: investigator_app(u, llm=self.inv_llm)), LocalServer(lambda u: repairer_app(u, llm=self.rep_llm)),
                        LocalServer(lambda u: validator_app(u))]

    def coordinator(self, store_name: str, **settings) -> Coordinator:
        s = Settings(investigator_url=self.servers[0].url, repairer_url=self.servers[1].url, validator_url=self.servers[2].url,
                     artifacts_dir=os.path.join(self.tmp, "artifacts", store_name), **settings)
        return Coordinator(CountingBackend(os.path.join(self.tmp, "store", store_name)), s)

    def build(self, sc, ws_name: str, raw_hook=None):
        return build(sc, self.tmp, raw_hook=raw_hook, ws_dir=os.path.join(self.ws_root, ws_name), truth_dir=os.path.join(self.truth_root, ws_name))

    def close(self):
        for s in self.servers:
            s.stop()
