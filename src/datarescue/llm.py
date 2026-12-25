"""Model access. NVIDIA NIM (OpenAI-compatible) for real runs; ScriptedLLM only for tests.

Models never get tools directly. Each call is text in, one JSON object out; the agent code decides what (if anything) runs.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
from typing import Callable

from .guardrails import GuardrailViolation, TokenBudget


def extract_json(text: str) -> dict:
    text = re.sub(r"<think>.*?</think>", "", str(text), flags=re.S).strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text.strip(), flags=re.M).strip()
    start = text.find("{")
    while start != -1:
        depth, in_str, esc, closed = 0, False, False, False
        for i in range(start, len(text)):
            ch = text[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
            elif ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    closed = True
                    try:
                        obj = json.loads(text[start:i + 1])
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        pass
                    break
        if not closed:
            break                     # this object never closes: repair it rather than return one of its inner objects
        start = text.find("{", i + 1)
    repaired = repair_json(text[start:] if start != -1 else text)
    if repaired is not None:
        return repaired
    raise ValueError("no JSON object in model output")


def _first_key(pairs):
    out = {}
    for k, v in pairs:
        out.setdefault(k, v)          # a repeated key keeps its first value (models sometimes repeat a key and get cut off in the copy)
    return out


def _closers(s: str) -> str | None:
    """Closing characters for an unbalanced JSON prefix, or None if it is malformed rather than unfinished."""
    stack, in_str, esc = [], False, False
    for ch in s:
        if in_str:
            if esc:
                esc = False
            elif ch == "\\":
                esc = True
            elif ch == '"':
                in_str = False
        elif ch == '"':
            in_str = True
        elif ch in "{[":
            stack.append("}" if ch == "{" else "]")
        elif ch in "}]":
            if not stack or stack.pop() != ch:
                return None
    return ('"' if in_str else "") + "".join(reversed(stack))


def repair_json(text: str) -> dict | None:
    """Recover a JSON object from a reply that was cut off (token limit) or lost a closing bracket before trailing prose.
    Tries the longest prefixes first, closing whatever is still open. Content is never invented: only closers are added,
    and anything the agent cites is still verified downstream."""
    start = text.find("{")
    if start == -1:
        return None
    body = text[start:]
    cuts = [len(body)] + [i + 1 for i in range(len(body) - 1, -1, -1) if body[i] in "}]\"0123456789el"][:400]
    cuts += [i for i in range(len(body) - 1, -1, -1) if body[i] == ","][:60]
    seen = set()
    for cut in cuts:
        if cut in seen or cut <= 1:
            continue
        seen.add(cut)
        prefix = body[:cut].rstrip().rstrip(",:")
        close = _closers(prefix)
        if close is None:
            continue
        try:
            obj = json.loads(prefix + close, object_pairs_hook=_first_key)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            obj.setdefault("_repaired", True)
            return obj
    return None


class Usage:
    def __init__(self):
        self.calls: list[dict] = []
        self._lock = threading.Lock()

    def add(self, agent: str, task: str, pt: int, ct: int, secs: float, model: str, measured: bool = False) -> None:
        with self._lock:
            self.calls.append({"agent": agent, "task": task, "prompt": pt, "completion": ct, "seconds": round(secs, 3), "model": model,
                               "tokens_measured": measured})

    def summary(self, since: int = 0) -> dict:
        c = self.calls[since:]
        p, o = sum(x["prompt"] for x in c), sum(x["completion"] for x in c)
        by = {}
        for x in c:
            by.setdefault(x["agent"], 0)
            by[x["agent"]] += x["prompt"] + x["completion"]
        return {"calls": len(c), "prompt_tokens": p, "completion_tokens": o, "total_tokens": p + o, "by_agent": by,
                "llm_seconds": round(sum(x["seconds"] for x in c), 2),
                "calls_tokens_measured": sum(1 for x in c if x.get("tokens_measured")), "calls_tokens_estimated": sum(1 for x in c if not x.get("tokens_measured")),
                "models": sorted({x["model"] for x in c})}


class BaseLLM:
    model = "base"

    def __init__(self):
        self.usage = Usage()
        self.budget: TokenBudget | None = None
        self.transcript: list[dict] = []        # every request and response, for audit and attack evidence
        self.keep_transcript = True

    def _raw(self, system: str, user: str) -> tuple[str, int, int, bool]:
        """Returns (text, prompt_tokens, completion_tokens, tokens_measured_by_provider)."""
        raise NotImplementedError

    def _record(self, agent, task, system, user, output):
        if self.keep_transcript:
            self.transcript.append({"agent": agent, "task": task, "system_sha": __import__("hashlib").sha256(system.encode()).hexdigest()[:16],
                                    "user": user, "output": output, "model": self.model})

    def call(self, agent: str, task: str, system: str, user: str) -> dict:
        last = None
        for attempt in range(2):
            t0 = time.time()
            u = user if attempt == 0 else user + ("\n\nYour last reply was cut off by the length limit. Reply with ONE short JSON object: "
                                                  "keep every 'why' and 'claim' under 25 words." if getattr(self, "last_truncated", False)
                                                  else "\n\nYour last reply was not valid JSON. Reply with ONE JSON object only.")
            text, pt, ct, measured = self._raw(system, u)
            self.usage.add(agent, task, pt, ct, time.time() - t0, self.model, measured)
            self._record(agent, task, system, u, text)
            if self.budget:
                self.budget.charge(pt + ct)
            try:
                return extract_json(text)
            except ValueError as e:
                last = e
        raise ValueError(f"{agent}/{task}: no JSON after retry ({last})")


class NimLLM(BaseLLM):
    def __init__(self, model: str | None = None, base_url: str | None = None, max_tokens: int | None = None):
        super().__init__()
        from langchain_openai import ChatOpenAI
        key = os.getenv("NVIDIA_API_KEY", "")
        if not key:
            raise GuardrailViolation("llm_key_missing", "set NVIDIA_API_KEY")
        self.model = model or os.getenv("DR_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
        max_tokens = max_tokens or int(os.getenv("DR_MAX_TOKENS", "6000"))     # reasoning models spend part of this before the JSON
        self.chat = ChatOpenAI(model=self.model, base_url=base_url or os.getenv("DR_LLM_BASE_URL", "https://integrate.api.nvidia.com/v1"),
                               api_key=key, temperature=float(os.getenv("DR_TEMPERATURE", "0.2")), max_tokens=max_tokens,
                               timeout=float(os.getenv("DR_LLM_TIMEOUT", "360")), max_retries=int(os.getenv("DR_LLM_RETRIES", "2")))

    def _raw(self, system, user):
        msg = self._invoke_with_backoff([("system", system), ("human", user)])
        um = getattr(msg, "usage_metadata", None) or {}
        measured = bool(um.get("input_tokens")) and um.get("output_tokens") is not None
        pt = int(um.get("input_tokens") or (len(system) + len(user)) // 4)       # estimate (chars/4) only if the provider sent no usage
        ct = int(um.get("output_tokens") or len(str(msg.content)) // 4)
        self.last_truncated = (getattr(msg, "response_metadata", None) or {}).get("finish_reason") == "length"
        return str(msg.content), pt, ct, measured


    def _invoke_with_backoff(self, messages):
        """A rate limit (HTTP 429) is waited out instead of failing the incident: 30 s, 60 s, 120 s, 240 s, 300 s
        (about 12.5 minutes in all, DR_RATE_LIMIT_WAITS to change). Other errors are raised at once."""
        waits = [int(x) for x in os.getenv("DR_RATE_LIMIT_WAITS", "30,60,120,240,300").split(",") if x.strip()]
        for i in range(len(waits) + 1):
            try:
                return self.chat.invoke(messages)
            except Exception as e:  # noqa: BLE001
                if i == len(waits) or not is_rate_limit(e):
                    raise
                time.sleep(waits[i])


def is_rate_limit(e: BaseException) -> bool:
    text = f"{type(e).__name__} {e}"
    return "RateLimit" in text or "429" in text or "Too Many Requests" in text


class ScriptedLLM(BaseLLM):
    """For tests only: handler(agent, task, system, user) -> dict. Never used for a reported result."""
    model = "scripted-test-model"

    def __init__(self, handler: Callable[[str, str, str, str], dict]):
        super().__init__()
        self.handler = handler
        self.prompts: list[tuple[str, str, str, str]] = []

    def call(self, agent, task, system, user):
        self.prompts.append((agent, task, system, user))
        out = self.handler(agent, task, system, user)
        pt, ct = (len(system) + len(user)) // 4, len(json.dumps(out)) // 4
        self.usage.add(agent, task, pt, ct, 0.0, self.model, measured=False)
        self._record(agent, task, system, user, json.dumps(out))
        if self.budget:
            self.budget.charge(pt + ct)
        return out


def make_llm(role: str) -> BaseLLM:
    """Per-role model choice: DR_MODEL_<ROLE> overrides DR_MODEL (e.g. a smaller model for the Repairer)."""
    return NimLLM(model=os.getenv(f"DR_MODEL_{role.upper()}") or None)
