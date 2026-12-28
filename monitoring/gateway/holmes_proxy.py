"""Read-only sanitizing proxy between HolmesGPT and Prometheus/Grafana.

Enforces data minimization at the network/API boundary so HolmesGPT can only read
allowlisted aggregate metrics and allowlisted dashboard definitions and projected moderation events — never
raw logs, datasource credentials, user directories, or arbitrary high-cardinality series.
"""
import secrets
import hmac
from datetime import datetime, timezone
import json
from pathlib import Path
import os
import re
from urllib.parse import urlencode

import httpx
from fastapi import FastAPI, HTTPException, Request, Response

app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

PROMETHEUS_URL = os.getenv("PROMETHEUS_UPSTREAM", "http://prometheus:9090").rstrip("/")
GRAFANA_URL = os.getenv("GRAFANA_UPSTREAM", "http://grafana:3000").rstrip("/")

ALLOWED_METRIC_PREFIXES = (
    "mai_",
    "llm_tokens_total",
    "up",
    "container_",
    "node_",
    "process_",
    "prometheus_",
)
ALLOWED_DASHBOARD_UIDS = frozenset(
    uid.strip()
    for uid in os.getenv("HOLMES_ALLOWED_DASHBOARDS", "mai-overview,mai-security,mai-incidents").split(",")
    if uid.strip()
)
DISALLOWED_LABEL_NAMES = frozenset({
    "user", "username", "email", "phone", "full_name", "fio",
    "text", "prompt", "message", "content", "body",
    "token", "secret", "password", "authorization", "cookie", "api_key",
})
PROMQL_FUNCTIONS = frozenset({
    "sum", "avg", "min", "max", "count", "topk", "bottomk", "quantile", "stddev", "stdvar",
    "rate", "irate", "increase", "delta", "idelta", "deriv", "changes", "resets",
    "histogram_quantile", "clamp", "clamp_min", "clamp_max", "abs", "ceil", "floor", "round",
    "scalar", "vector", "absent", "absent_over_time", "present_over_time",
    "avg_over_time", "min_over_time", "max_over_time", "sum_over_time", "count_over_time",
    "quantile_over_time", "by", "without", "on", "ignoring", "group_left", "group_right",
    "and", "or", "unless", "bool", "offset", "inf", "nan",
})

MAX_PROMQL_LEN = 1024
MAX_TIMEOUT_SECONDS = 15
MAX_RANGE_SECONDS = 86400
MIN_STEP_SECONDS = 15.0

_METRIC_NAME_RE = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\b")
_WILDCARD_NAME_RE = re.compile(r"__name__\s*=~")
_LABEL_MATCH_RE = re.compile(r"([a-zA-Z_][a-zA-Z0-9_]*)\s*(?:=|!=|=~|!~)")
_STRING_LITERAL_RE = re.compile(r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|`[^`]*`')
_DURATION_RE = re.compile(r"\b\d+[smhdwy]\b")
_STEP_DURATION_RE = re.compile(r"^(\d+(?:\.\d+)?)(s|m|h|d)?$")


def _parse_prom_timestamp(raw: str) -> float:
    try:
        return float(raw)
    except ValueError:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()


def _parse_prom_step(raw: str) -> float:
    m = _STEP_DURATION_RE.fullmatch(raw.strip())
    if not m:
        raise ValueError("invalid step")
    val = float(m.group(1))
    unit = m.group(2) or "s"
    return val * {"s": 1.0, "m": 60.0, "h": 3600.0, "d": 86400.0}[unit]


def validate_query_range(params: dict[str, str]) -> None:
    """Enforce bounded query_range window (<=24h) and minimum step (>=15s) to prevent DoS."""
    try:
        start = _parse_prom_timestamp(params["start"])
        end = _parse_prom_timestamp(params["end"])
        step = _parse_prom_step(params["step"])
    except (KeyError, TypeError, ValueError, OverflowError):
        raise HTTPException(400, "Invalid query_range start, end, or step") from None
    span = end - start
    if span <= 0 or span > MAX_RANGE_SECONDS:
        raise HTTPException(400, "query_range interval must be positive and at most 24 hours")
    if step < MIN_STEP_SECONDS:
        raise HTTPException(400, "query_range step must be at least 15 seconds")


def validate_promql(query: str) -> None:
    """Validate that a PromQL expression only accesses allowlisted aggregate metrics."""
    if not isinstance(query, str) or not query.strip():
        raise HTTPException(400, "Empty PromQL query")
    if len(query) > MAX_PROMQL_LEN:
        raise HTTPException(400, "PromQL query exceeds maximum length")
    if "__name__" in query or re.search(r"(?<![A-Za-z0-9_:])\{", query):
        raise HTTPException(403, "Wildcard metric name selectors are not permitted")

    stripped = _STRING_LITERAL_RE.sub('""', query)
    for label in _LABEL_MATCH_RE.findall(stripped):
        if label.lower() in DISALLOWED_LABEL_NAMES:
            raise HTTPException(403, f"Disallowed label in query: {label}")

    # Remove label matcher blocks {...} before scanning metric identifiers
    no_braces = re.sub(r"\{[^}]*\}", " ", stripped)
    no_durations = _DURATION_RE.sub(" ", no_braces)
    for ident in _METRIC_NAME_RE.findall(no_durations):
        lower = ident.lower()
        if lower in PROMQL_FUNCTIONS or lower in ("le", "job", "channel", "scope", "source", "reason", "result", "action", "detector", "severity", "instance"):
            continue
        if not any(ident == prefix or ident.startswith(prefix) for prefix in ALLOWED_METRIC_PREFIXES):
            raise HTTPException(403, f"Metric not in Holmes allowlist: {ident}")


def validate_grafana_path(path: str, method: str) -> None:
    """Allow only read-only dashboard metadata and permission introspection."""
    if method != "GET":
        raise HTTPException(403, "Only GET requests are allowed to Grafana")
    clean = "/" + path.lstrip("/")
    if clean == "/api/access-control/user/permissions":
        return
    if clean == "/api/search":
        return
    match = re.fullmatch(r"/api/dashboards/uid/([A-Za-z0-9_-]{1,64})", clean)
    if match:
        if match.group(1) not in ALLOWED_DASHBOARD_UIDS:
            raise HTTPException(403, "Dashboard UID is not in Holmes allowlist")
        return
    raise HTTPException(403, "Grafana endpoint is blocked by Holmes read-only policy")


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@app.api_route("/prometheus/{path:path}", methods=["GET", "POST"])
async def proxy_prometheus(path: str, request: Request) -> Response:
    require_token(request)
    clean = "/" + path.lstrip("/")
    allowed_paths = {
        "/api/v1/query",
        "/api/v1/query_range",
        "/api/v1/alerts",
        "/api/v1/rules",
        "/api/v1/status/buildinfo",
        "/api/v1/status/runtimeinfo",
        "/-/ready",
        "/-/healthy",
    }
    if clean not in allowed_paths and not re.fullmatch(r"/api/v1/label/[a-zA-Z_][a-zA-Z0-9_]*/values", clean):
        raise HTTPException(403, "Prometheus endpoint is not allowed for Holmes")

    params = dict(request.query_params)
    if request.method == "POST":
        form = await request.form()
        for k, v in form.items():
            if isinstance(v, str):
                params[k] = v

    if "/label/" in clean:
        label = clean.split("/")[-2]
        if label not in {"__name__", "job", "source", "channel", "scope", "reason", "detector", "action", "result"}:
            raise HTTPException(403, "Label not allowed")
    if clean in ("/api/v1/query", "/api/v1/query_range"):
        validate_promql(params.get("query", ""))
        if clean == "/api/v1/query_range":
            validate_query_range(params)
        params["timeout"] = f"{MAX_TIMEOUT_SECONDS}s"

    upstream = f"{PROMETHEUS_URL}{clean}"
    try:
        async with httpx.AsyncClient(timeout=MAX_TIMEOUT_SECONDS + 2, trust_env=False) as client:
            if request.method == "POST":
                resp = await client.post(upstream, data=params)
            else:
                resp = await client.get(upstream, params=params)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Prometheus upstream unavailable") from exc

    if resp.status_code != 200:
        raise HTTPException(502, "Prometheus request failed")
    if clean.startswith("/-/"):
        return Response(content="OK", media_type="text/plain")
    payload = resp.json()
    data = payload.get("data")
    if clean == "/api/v1/label/__name__/values":
        payload["data"] = [n for n in data if n.startswith(ALLOWED_METRIC_PREFIXES)]
    if clean == "/api/v1/alerts" and isinstance(data, dict) and isinstance(data.get("alerts"), list):
        allowed_labels = {"alertname", "severity", "job", "channel", "source", "scope"}
        projected = []
        for alert in data["alerts"]:
            if not isinstance(alert, dict):
                continue
            labels = alert.get("labels") if isinstance(alert.get("labels"), dict) else {}
            annotations = alert.get("annotations") if isinstance(alert.get("annotations"), dict) else {}
            projected.append({
                "labels": {k: v for k, v in labels.items() if k in allowed_labels},
                "annotations": {"summary": annotations["summary"]} if "summary" in annotations else {},
                "state": alert.get("state"),
                "activeAt": alert.get("activeAt"),
            })
        payload["data"] = {"alerts": projected}
    if clean in ("/api/v1/query", "/api/v1/query_range") and isinstance(data, dict):
        allowed = {"__name__", "job", "source", "channel", "scope", "reason", "result",
                   "detector", "action", "le", "severity", "operation", "outcome"}
        for row in data.get("result", []):
            if isinstance(row, dict) and "metric" in row:
                row["metric"] = {k: v for k, v in row["metric"].items() if k in allowed}
    return Response(content=json.dumps(payload), media_type="application/json")


@app.api_route("/grafana/{path:path}", methods=["GET", "POST", "PUT", "DELETE", "PATCH"])
async def proxy_grafana(path: str, request: Request) -> Response:
    validate_grafana_path(path, request.method)
    require_token(request)
    clean = "/" + path.lstrip("/")
    params = dict(request.query_params)
    if clean == "/api/search":
        params["type"] = "dash-db"

    headers = grafana_headers()
    upstream = f"{GRAFANA_URL}{clean}"
    if params:
        upstream = f"{upstream}?{urlencode(params)}"

    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            resp = await client.get(upstream, headers=headers)
    except httpx.HTTPError as exc:
        raise HTTPException(502, "Grafana upstream unavailable") from exc

    content = resp.content
    if resp.status_code != 200:
        raise HTTPException(502, "Grafana request failed")
    if clean == "/api/search":
        try:
            items = json.loads(content)
            if not isinstance(items, list):
                raise ValueError("Expected dashboard list")
            filtered = [item for item in items if isinstance(item, dict) and item.get("uid") in ALLOWED_DASHBOARD_UIDS]
            content = json.dumps(filtered).encode("utf-8")
        except ValueError:
            raise HTTPException(502, "Invalid dashboard list") from None

    return Response(
        content=content,
        status_code=resp.status_code,
        media_type=resp.headers.get("content-type", "application/json"),
    )


def require_token(request: Request):
    try:
        expected = Path("/run/secrets/holmes_proxy_token").read_text().strip()
    except OSError:
        raise HTTPException(503, "Proxy auth unavailable") from None
    header = request.headers.get("authorization", "")
    if len(expected) < 32 or not header.isascii() or not secrets.compare_digest(header, "Bearer " + expected):
        raise HTTPException(401, "Proxy authentication required")


def grafana_headers():
    try:
        key = Path(os.environ["GRAFANA_API_KEY_FILE"]).read_text().strip()
    except (KeyError, OSError, UnicodeError):
        raise HTTPException(503, "Dashboard credential unavailable") from None
    if not key:
        raise HTTPException(503, "Dashboard credential unavailable")
    return {"Authorization": "Bearer " + key}


# Ephemeral key, local to the single proxy worker. Restart breaks linkability.
_ALIAS_KEY = secrets.token_bytes(32)
SELECTOR = '{service="mai-agent-backend"}'
EVENTS = {"security.session.warned", "security.session.terminated",
          "security.profanity.detected", "security.spam.detected"}
LOGQL = SELECTOR + ' | json | incident_id!="" | __error__=""'


def project(line):
    try:
        data = json.loads(line)
    except (ValueError, TypeError):
        return None
    if not isinstance(data, dict) or data.get("service") != "mai-agent-backend":
        return None
    event, channel = data.get("event"), data.get("channel")
    if not isinstance(event, str) or event not in EVENTS or channel not in ("web", "telegram"):
        return None
    row = {"event": event, "channel": channel}
    cid = data.get("conversation_id")
    if isinstance(cid, str) and re.fullmatch("[a-f0-9]{32}", cid):
        digest = hmac.digest(_ALIAS_KEY, (channel + ":" + cid).encode(), "sha256")
        row["session_alias"] = "s-" + digest.hex()[:20]
    for field in ("points", "score", "threshold"):
        value = data.get(field)
        if type(value) is int and 0 <= value <= 1000:
            row[field] = value
    return row


@app.get("/loki/api/v1/query_range")
async def incidents(request: Request):
    require_token(request)
    params = request.query_params
    if set(params) - {"query", "start", "end", "limit"} or len(params.multi_items()) != len(params):
        raise HTTPException(400, "Unexpected parameters")
    if params.get("query") not in (SELECTOR, '{job="test_endpoint"}'):
        raise HTTPException(403, "Only the fixed moderation selector is supported")
    try:
        start, end = (datetime.fromisoformat(params[k]) for k in ("start", "end"))
        limit = min(100, int(params.get("limit", "100")))
        if (limit < 1 or not 0 < (end-start).total_seconds() <= 86400
                or (end-datetime.now(timezone.utc)).total_seconds() > 60):
            raise ValueError
    except (KeyError, TypeError, ValueError, OverflowError):
        raise HTTPException(400, "Expected an RFC3339 interval of up to 24 hours") from None
    upstream = GRAFANA_URL + "/api/datasources/proxy/uid/loki/loki/api/v1/query_range"
    query = dict(query=LOGQL, start=start.isoformat(), end=end.isoformat(), limit=limit)
    rows = []
    try:
        async with httpx.AsyncClient(timeout=10, trust_env=False) as client:
            resp = await client.get(upstream, headers=grafana_headers(), params=query)
            resp.raise_for_status()
            data = resp.json()
            if data["status"] != "success" or data["data"]["resultType"] != "streams":
                raise ValueError
            for stream in data["data"]["result"]:
                for stamp, line, *_ in stream["values"]:
                    item = project(line)
                    if item and re.fullmatch(r"[0-9]{19}", stamp):
                        rows.append([stamp, json.dumps(item)])
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        raise HTTPException(502, "Loki incident query failed") from None
    result = [{"stream": {"service": "mai-agent-backend"},
               "values": sorted(rows, reverse=True)[:limit]}] if rows else []
    return {"status": "success", "data": {"resultType": "streams", "result": result}}
