"""Offline checks: MAI auth must never affect other hosts or send an empty key."""
import os
import httpx
from start import mai_auth

previous = os.environ.get("MAI_API_KEY")
try:
    os.environ["MAI_API_KEY"] = "offline-test-key"
    request = httpx.Request("POST", "https://api-ai.mai.ru/v1/chat/completions",
                            headers={"Authorization": "Bearer sdk-placeholder"})
    mai_auth(request)
    assert "Authorization" not in request.headers
    assert request.headers["x-api-key"] == "offline-test-key"
    for url in ("http://grafana:3000/api/search", "https://api-ai.mai.ru.example.org/v1"):
        request = httpx.Request("GET", url, headers={"Authorization": "Bearer unchanged"})
        mai_auth(request)
        assert request.headers["Authorization"] == "Bearer unchanged"
        assert "x-api-key" not in request.headers
    os.environ["MAI_API_KEY"] = ""
    try:
        mai_auth(httpx.Request("POST", "https://api-ai.mai.ru/v1/chat/completions"))
    except RuntimeError:
        pass
    else:
        raise AssertionError("An empty key must fail before sending a request")
finally:
    if previous is None:
        os.environ.pop("MAI_API_KEY", None)
    else:
        os.environ["MAI_API_KEY"] = previous
print("MAI authentication checks passed; no network calls made.")

for endpoint in ("http://api-ai.mai.ru/v1", "https://api-ai.mai.ru:444/v1"):
    try:
        mai_auth(httpx.Request("POST", endpoint))
    except RuntimeError:
        pass
    else:
        raise AssertionError("Untrusted relay transport")
redirect = httpx.Request("GET","https://example.invalid/",headers={"x-api-key":"fixture"})
mai_auth(redirect)
assert "x-api-key" not in redirect.headers
