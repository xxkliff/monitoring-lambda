"""MAI relay compatibility; all other destinations retain normal authentication."""
import os
from pathlib import Path
import runpy
import sys

import certifi
import httpx


def mai_auth(request):
    request.headers.pop("x-api-key", None)
    if request.url.host == "holmes-proxy":
        token = os.environ.get("HOLMES_PROXY_TOKEN", "").strip()
        if token:
            request.headers["Authorization"] = "Bearer " + token
        return
    if request.url.host == "api-ai.mai.ru":
        if request.url.scheme != "https" or request.url.port not in (None, 443):
            raise RuntimeError("Unexpected relay origin")
        key = os.environ.get("MAI_API_KEY", "").strip()
        if not key:
            raise RuntimeError("Configure the Holmes model credential")
        request.headers.pop("Authorization", None)
        request.headers["x-api-key"] = key


def load_credentials():
    os.environ["HOLMES_PROXY_TOKEN"] = Path("/run/secrets/holmes_proxy_token").read_text().strip()
    for name in ("MAI_API_KEY",):
        if path := os.getenv(name + "_FILE"):
            value = Path(path).read_text().strip()
            if not value:
                raise RuntimeError("Missing Holmes credential")
            os.environ[name] = value


def check_policy():
    import yaml
    cfg = yaml.safe_load(Path("/root/.holmes/config.yaml").read_text())["toolsets"]
    enabled = {name for name, settings in cfg.items() if settings.get("enabled")}
    if enabled != {"prometheus/metrics", "grafana/dashboards", "grafana/loki"}:
        raise RuntimeError("Unexpected enabled toolsets")
    grafana = cfg["grafana/dashboards"]["config"]
    if (cfg["grafana/loki"]["config"]["api_url"] != "http://holmes-proxy:8082"
            or grafana["api_url"] != "http://holmes-proxy:8082/grafana" or grafana["enable_rendering"]
            or cfg["prometheus/metrics"]["config"]["prometheus_url"] != "http://holmes-proxy:8082/prometheus"):
        raise RuntimeError("Unexpected monitoring tool endpoint")
    with httpx.Client(trust_env=False, timeout=8) as client:
        response = client.get("http://holmes-proxy:8082/grafana/api/access-control/user/permissions",
                              headers={"Authorization": "Bearer " + os.environ["HOLMES_PROXY_TOKEN"]})
        response.raise_for_status()
        permissions = response.json()
        if "dashboards:read" not in permissions or any(
            action.rsplit(":", 1)[-1] not in {"read", "get", "list", "query", "access"}
            for action in permissions
        ):
            raise RuntimeError("Unexpected Grafana permissions")


def main():
    load_credentials()
    import time
    for attempt in range(20):
        try:
            check_policy()
            break
        except httpx.TransportError:
            if attempt == 19:
                raise
            time.sleep(3)
    # Keep the usual public roots and add the MAI chain, without disabling TLS checks.
    bundle = Path("/tmp/holmes-ca.pem")
    bundle.write_bytes(Path(certifi.where()).read_bytes() + b"\n" +
                       Path("/opt/monitoring/mai-api-ca-chain.pem").read_bytes())
    os.environ["SSL_CERT_FILE"] = str(bundle)
    os.environ["REQUESTS_CA_BUNDLE"] = str(bundle)
    # httpx can follow redirects inside send(). Apply the key per outbound hop.
    sync_send = httpx.Client._send_single_request
    async_send = httpx.AsyncClient._send_single_request

    def send(self, request, *args, **kwargs):
        mai_auth(request)
        return sync_send(self, request, *args, **kwargs)

    async def asend(self, request, *args, **kwargs):
        mai_auth(request)
        return await async_send(self, request, *args, **kwargs)

    httpx.Client._send_single_request = send
    httpx.AsyncClient._send_single_request = asend
    # An empty key still permits inspecting tool health, but never invokes the relay.
    os.environ.setdefault("OPENAI_API_KEY", "not-configured")
    sys.path.insert(0, "/app")
    os.chdir("/app")
    runpy.run_path("/app/server.py", run_name="__main__")


if __name__ == "__main__":
    main()
