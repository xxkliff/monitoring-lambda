"""Isolated HTTP benchmark. No external network, credentials or real model."""
import asyncio
import math
import sys
import time
from collections import Counter

import httpx


def serve():
    import uvicorn
    from app.main import app
    from app.hermes_client import hermes_manager
    from app import metrics

    async def start(sid):
        return sid

    async def prompt(sid, hid, text):
        await asyncio.sleep(1)
        return "ok", hid

    async def classify(*args, **kwargs):
        return "no_match"

    hermes_manager.start_session = start
    hermes_manager.prompt = prompt
    metrics.detector.classify = classify
    uvicorn.run(app, host="0.0.0.0", port=8000, access_log=False)


async def main():
    ids = []
    async with httpx.AsyncClient(base_url="http://api:8000", timeout=12, trust_env=False,
                                 limits=httpx.Limits(max_connections=120)) as client:
        for _ in range(35):
            try:
                if (await client.get("/ready")).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
        else:
            raise RuntimeError("Backend not ready")

        async def stage(label, n, rate, create=False):
            t0 = time.perf_counter()
            codes = Counter()
            times = []

            async def send(i):
                if rate:
                    await asyncio.sleep(max(0, t0 + i/rate - time.perf_counter()))
                t = time.perf_counter()
                try:
                    if create:
                        r = await client.post("/chat/sessions", json={})
                    else:
                        r = await client.post(f"/chat/sessions/{ids[i % len(ids)]}/messages",
                                              json={"content": "Какие документы нужны?"})
                    codes[r.status_code] += 1
                    if r.is_success:
                        if create:
                            ids.append(r.json()["id"])
                        else:
                            assert r.json()["content"] == "ok"
                        times.append(time.perf_counter()-t)
                except httpx.HTTPError as exc:
                    codes[type(exc).__name__] += 1

            await asyncio.gather(*(send(i) for i in range(n)))
            times.sort()
            percentiles = [round(times[math.ceil(len(times)*p)-1]*1000)
                           for p in (.5, .95, .99)] if times else []
            print(label, dict(codes), "seconds", round(time.perf_counter()-t0, 2),
                  "success p50/95/99 ms", percentiles)
            return len(times)

        if await stage("create", 500, 40, True) != 500:
            raise RuntimeError("Session creation incomplete")
        for rate in (10, 25, 50):
            await stage(f"{rate}/s", rate*10, rate)
        await stage("burst", 100, 0)
        await asyncio.sleep(3)
        await stage("recovery", 20, 5)


if __name__ == "__main__":
    if sys.argv[1:] == ["run"]:
        asyncio.run(main())
    else:
        serve()
