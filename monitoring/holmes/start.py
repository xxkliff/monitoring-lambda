"""MAI relay compatibility; all other destinations retain normal authentication."""
import os
from pathlib import Path
import runpy
import sys

import certifi
import httpx


def mai_auth(request):
    if request.url.host == "api-ai.mai.ru":
        key = os.environ.get("MAI_API_KEY", "").strip()
        if not key:
            raise RuntimeError("Set MAI_API_KEY in .env.holmes before asking Holmes")
        request.headers.pop("Authorization", None)
        request.headers["x-api-key"] = key


def main():
    # Keep the usual public roots and add the MAI chain, without disabling TLS checks.
    bundle = Path("/tmp/holmes-ca.pem")
    bundle.write_bytes(Path(certifi.where()).read_bytes() + b"\n" +
                       Path("/opt/monitoring/mai-api-ca-chain.pem").read_bytes())
    os.environ["SSL_CERT_FILE"] = str(bundle)
    os.environ["REQUESTS_CA_BUNDLE"] = str(bundle)
    sync_send = httpx.Client.send
    async_send = httpx.AsyncClient.send

    def send(self, request, *args, **kwargs):
        mai_auth(request)
        return sync_send(self, request, *args, **kwargs)

    async def asend(self, request, *args, **kwargs):
        mai_auth(request)
        return await async_send(self, request, *args, **kwargs)

    httpx.Client.send = send
    httpx.AsyncClient.send = asend
    # An empty key still permits inspecting tool health, but never invokes the relay.
    os.environ.setdefault("OPENAI_API_KEY", "not-configured")
    sys.path.insert(0, "/app")
    os.chdir("/app")
    runpy.run_path("/app/server.py", run_name="__main__")


if __name__ == "__main__":
    main()
