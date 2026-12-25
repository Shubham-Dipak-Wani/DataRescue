"""A2A plumbing shared by the three agent services (a2a-sdk, protocol v1.0, JSON-RPC binding).

Each agent is its own HTTP service with a public Agent Card at /.well-known/agent-card.json and a JSON-RPC endpoint at /.
Requests carry one data part (a JSON object); replies are one data message. Calls require the agent token (DR_AGENT_TOKEN, sent in
the x-datarescue-agent-token header; on Cloud Run, IAM additionally requires a Google ID token in Authorization),
so only the coordinator can task an agent. Each agent accepts workspaces only under DR_WORKSPACES (no arbitrary paths).
"""
from __future__ import annotations

import asyncio
import hmac
import os
import threading
import time
import traceback
from typing import Awaitable, Callable

import httpx
from fastapi import FastAPI
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from a2a.client import ClientConfig, create_client
from a2a.helpers.proto_helpers import get_data_parts, new_data_message
from a2a.server.agent_execution import AgentExecutor, RequestContext
from a2a.server.events import EventQueue
from a2a.server.request_handlers import DefaultRequestHandler
from a2a.server.routes import add_a2a_routes_to_fastapi, create_agent_card_routes, create_jsonrpc_routes
from a2a.server.tasks import InMemoryTaskStore
from a2a.types import AgentCapabilities, AgentCard, AgentInterface, AgentSkill, Role, SendMessageRequest

Handler = Callable[[dict], dict]
TOKEN_HEADER = "x-datarescue-agent-token"     # app-level credential; Authorization stays free for Cloud Run IAM ID tokens


def workspace_root(ws_id: str) -> str:
    base = os.path.realpath(os.getenv("DR_WORKSPACES", "./var/workspaces"))
    if not isinstance(ws_id, str) or not ws_id or "/" in ws_id or "\\" in ws_id or ws_id.startswith("."):
        raise PermissionError("invalid workspace id")
    path = os.path.realpath(os.path.join(base, ws_id))
    if not path.startswith(base + os.sep) or not os.path.isdir(path):
        raise PermissionError(f"unknown workspace {ws_id!r}")
    return path


class _Executor(AgentExecutor):
    def __init__(self, name: str, handler: Handler):
        self.name = name
        self.handler = handler

    async def execute(self, context: RequestContext, event_queue: EventQueue) -> None:
        parts = get_data_parts(context.message.parts) if context.message else []
        payload = parts[0] if parts else {}
        if not isinstance(payload, dict):
            payload = {"_raw": payload}
        try:
            result = await asyncio.to_thread(self.handler, payload)
        except Exception as e:  # noqa: BLE001  errors travel back over the protocol, not as a crash
            result = {"error": f"{type(e).__name__}: {e}", "trace": traceback.format_exc(limit=3)[-800:]}
        await event_queue.enqueue_event(new_data_message({"agent": self.name, "result": result}, role=Role.ROLE_AGENT))

    async def cancel(self, context, event_queue) -> None:
        return None


class _BearerAuth(BaseHTTPMiddleware):
    """The expected token is fixed when the service starts; nothing a caller sends can change it."""

    def __init__(self, app, token: str):
        super().__init__(app)
        self.token = token

    async def dispatch(self, request, call_next):
        if request.url.path.startswith("/.well-known/") or request.url.path == "/healthz":
            return await call_next(request)
        want = self.token
        got = request.headers.get(TOKEN_HEADER, "")
        if not want or not hmac.compare_digest(got, want):
            return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


def build_agent_app(name: str, description: str, skill_id: str, skill_desc: str, handler: Handler, public_url: str,
                    token: str | None = None) -> FastAPI:
    token = token if token is not None else os.getenv("DR_AGENT_TOKEN", "")
    if len(token) < 16:
        raise RuntimeError("DR_AGENT_TOKEN must be set (16+ chars) before an agent service starts")
    card = AgentCard(
        name=name, description=description, version="1.0.0",
        default_input_modes=["application/json"], default_output_modes=["application/json"],
        capabilities=AgentCapabilities(streaming=False),
        skills=[AgentSkill(id=skill_id, name=skill_id.replace("_", " "), description=skill_desc, tags=["data-incident", "datarescue"])],
        supported_interfaces=[AgentInterface(protocol_binding="JSONRPC", protocol_version="1.0", url=public_url)],
    )
    rh = DefaultRequestHandler(agent_executor=_Executor(name, handler), task_store=InMemoryTaskStore(), agent_card=card)
    app = FastAPI(title=f"DataRescue {name}")
    app.add_middleware(_BearerAuth, token=token)
    add_a2a_routes_to_fastapi(app, agent_card_routes=create_agent_card_routes(card), jsonrpc_routes=create_jsonrpc_routes(rh, rpc_url="/"))

    @app.get("/healthz")
    def healthz():
        return {"ok": True, "agent": name}

    return app


# ---------------------------------------------------------------- client
def _struct_to_py(d):
    if isinstance(d, dict):
        return {k: _struct_to_py(v) for k, v in d.items()}
    if isinstance(d, list):
        return [_struct_to_py(x) for x in d]
    if isinstance(d, float) and d.is_integer() and abs(d) < 2**53:
        return int(d)
    return d


async def acall(url: str, payload: dict, timeout: float | None = None) -> dict:
    timeout = timeout or float(os.getenv("DR_A2A_TIMEOUT", "3600"))   # an investigation is up to 15 model calls of up to minutes each
    """Send one A2A message (data part) to the agent at url; return the agent's result dict."""
    headers = {TOKEN_HEADER: os.getenv("DR_AGENT_TOKEN", "")}
    if os.getenv("DR_USE_ID_TOKEN") == "1":       # Cloud Run: also pass IAM (roles/run.invoker) with a Google ID token
        import google.auth.transport.requests
        import google.oauth2.id_token
        aud = url.rstrip("/")
        headers["Authorization"] = "Bearer " + google.oauth2.id_token.fetch_id_token(google.auth.transport.requests.Request(), aud)
    async with httpx.AsyncClient(timeout=timeout, headers=headers) as hc:
        client = await create_client(url, ClientConfig(streaming=False, httpx_client=hc))
        msg = new_data_message(payload, role=Role.ROLE_USER)
        async for ev in client.send_message(SendMessageRequest(message=msg)):
            if ev.HasField("message") and ev.message.parts:
                return _struct_to_py(_data_of(ev.message))["result"]
            if ev.HasField("task") and ev.task.status.message.parts:
                return _struct_to_py(_data_of(ev.task.status.message))["result"]
    raise RuntimeError(f"no reply from agent at {url}")


def _data_of(message) -> dict:
    d = get_data_parts(message.parts)[0]
    return d if isinstance(d, dict) else {"result": d}


def call(url: str, payload: dict, timeout: float | None = None) -> dict:
    """Synchronous wrapper (the coordinator graph is synchronous)."""
    return asyncio.run(acall(url, payload, timeout))


# ---------------------------------------------------------------- local launcher (tests, local dev)
class LocalServer:
    """Run an agent app with uvicorn in a background thread on a free port."""

    def __init__(self, app_factory: Callable[[str], FastAPI]):
        import socket
        import uvicorn
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        self.port = s.getsockname()[1]
        s.close()
        self.url = f"http://127.0.0.1:{self.port}/"
        self.server = uvicorn.Server(uvicorn.Config(app_factory(self.url), host="127.0.0.1", port=self.port, log_level="warning"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            try:
                if httpx.get(self.url + "healthz", timeout=1).status_code == 200:
                    return
            except httpx.HTTPError:
                time.sleep(0.05)
        raise RuntimeError("agent server did not start")

    def stop(self):
        self.server.should_exit = True
        self.thread.join(timeout=5)
