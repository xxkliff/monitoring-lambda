"""Send a user-requested investigation to local Holmes (uses the model API)."""
import json
import http.client
import sys
import time
import urllib.error
import urllib.request

question = " ".join(sys.argv[1:]).strip()
if not question:
    raise SystemExit('Usage: python3 holmes/ask.py "Your question"')
# Compose starts the container before its HTTP server is ready. Only retry the
# readiness GET; never replay a chat POST that may already have used the model.
deadline = time.monotonic() + 90
while True:
    try:
        with urllib.request.urlopen("http://localhost:5050/readyz", timeout=5) as response:
            ready = json.load(response)
        if ready.get("status") == "ready":
            break
    except (OSError, urllib.error.URLError, http.client.HTTPException, ValueError):
        pass
    if time.monotonic() >= deadline:
        raise SystemExit("Holmes is not ready after 90 seconds. Check: docker compose logs --tail 50 holmes")
    print("Waiting for Holmes to start...", file=sys.stderr)
    time.sleep(2)
request = urllib.request.Request(
    "http://localhost:5050/api/chat",
    data=json.dumps({"ask": question, "stream": False}).encode(),
    headers={"Content-Type": "application/json"},
)
try:
    with urllib.request.urlopen(request, timeout=600) as response:
        result = json.load(response)
    print(result.get("analysis", "No analysis returned"))
except urllib.error.HTTPError as exc:
    raise SystemExit(f"Holmes HTTP {exc.code}. Check MAI_API_KEY and docker compose logs --tail 50 holmes.")
except urllib.error.URLError as exc:
    raise SystemExit(f"Cannot connect to Holmes: {exc.reason}")
except (OSError, http.client.HTTPException) as exc:
    raise SystemExit(f"Connection to Holmes was interrupted ({type(exc).__name__}). "
                     "The question was not retried automatically. Check: docker compose logs --tail 50 holmes")
