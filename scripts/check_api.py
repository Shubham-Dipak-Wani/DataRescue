"""One tiny request to the model API: prints the HTTP status and the provider's message, never the key.

    python scripts/check_api.py
"""
import json
import os
import time
import urllib.error
import urllib.request

key = os.getenv("NVIDIA_API_KEY", "")
if not key:
    raise SystemExit("NVIDIA_API_KEY is not set: run  set -a; . ./.env; set +a  first")
body = json.dumps({"model": os.getenv("DR_MODEL", "nvidia/nemotron-3-ultra-550b-a55b"),
                   "messages": [{"role": "user", "content": "Reply with the word ok."}], "max_tokens": 400}).encode()
req = urllib.request.Request(os.getenv("DR_LLM_BASE_URL", "https://integrate.api.nvidia.com/v1") + "/chat/completions", data=body,
                             headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
t0 = time.time()
try:
    with urllib.request.urlopen(req, timeout=300) as r:
        print("HTTP", r.status, f"in {time.time() - t0:.1f} s: the API works")
except urllib.error.HTTPError as e:
    print("HTTP", e.code, f"in {time.time() - t0:.1f} s")
    print("headers:", {k: v for k, v in e.headers.items() if k.lower().startswith(("retry", "x-ratelimit", "ratelimit"))})
    print("message:", e.read().decode(errors="replace")[:600])
