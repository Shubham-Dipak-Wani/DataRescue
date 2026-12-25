import os
from datarescue.agents.a2a_common import LocalServer
from datarescue.agents.services import investigator_app, repairer_app, validator_app
from datarescue.coordinator import Coordinator, Settings
from datarescue.llm import ScriptedLLM
from datarescue.memory import FileBackend
from datarescue.warehouse.faults import build, by_id


class Env:
    """Three real A2A agent servers (HTTP, bearer auth) + coordinator over a file-backed store, in a temp dir."""

    def __init__(self, tmp, handler=None):
        self.tmp = str(tmp)
        self.ws_root = os.path.join(self.tmp, "workspaces")
        self.truth_root = os.path.join(self.tmp, "hidden_truth")
        os.makedirs(self.ws_root, exist_ok=True)
        os.environ["DR_WORKSPACES"] = self.ws_root
        self.llm = ScriptedLLM(lambda *a: self.handler(*a))
        self.handler = handler
        self.servers = [LocalServer(lambda u: investigator_app(u, llm=self.llm)), LocalServer(lambda u: repairer_app(u, llm=self.llm)),
                        LocalServer(lambda u: validator_app(u))]
        self.settings = Settings(investigator_url=self.servers[0].url, repairer_url=self.servers[1].url, validator_url=self.servers[2].url,
                                 artifacts_dir=os.path.join(self.tmp, "artifacts"))
        self.store_dir = os.path.join(self.tmp, "store")

    def coordinator(self, **kw):
        s = Settings(**{**self.settings.__dict__, **kw})
        return Coordinator(FileBackend(self.store_dir), s)

    def scenario(self, sid, raw_hook=None):
        sc = by_id(sid)
        ws, truth = build(sc, self.tmp, raw_hook=raw_hook, ws_dir=os.path.join(self.ws_root, sid), truth_dir=os.path.join(self.truth_root, sid))
        return sc, ws, truth

    def close(self):
        for s in self.servers:
            s.stop()
