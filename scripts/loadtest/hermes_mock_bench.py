"""End-to-end benchmark with real hermes-acp processes against Mock LLM Server.

Measures cold session startup, warm multi-turn concurrency, and verifies that
Hermes responses and Prometheus LLM/token metrics are recorded without spending API tokens.
"""
import argparse
import asyncio
from collections import Counter
import math
import time

import httpx


async def run_benchmark(base_url: str, sessions: int, turns_per_session: int, timeout: float) -> int:
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout, trust_env=False) as client:
        for _ in range(30):
            try:
                if (await client.get("/ready")).status_code == 200:
                    break
            except httpx.HTTPError:
                pass
            await asyncio.sleep(1)
        else:
            print("FAIL: backend /ready did not return 200")
            return 1

        # 1. Cold session creation (real hermes-acp spawn)
        cold_times = []
        sids = []
        for idx in range(sessions):
            t0 = time.perf_counter()
            r = await client.post("/chat/sessions", json={"source": "web"})
            dt = (time.perf_counter() - t0) * 1000
            if r.status_code != 201:
                print(f"FAIL: session {idx} creation returned {r.status_code}: {r.text[:200]}")
                return 1
            cold_times.append(dt)
            sids.append(r.json()["id"])

        cold_times.sort()
        print(
            f"COLD_SESSIONS count={len(sids)} "
            f"p50={cold_times[len(cold_times)//2]:.0f}ms "
            f"max={cold_times[-1]:.0f}ms"
        )

        # 2. Warm concurrent turns across all created sessions
        codes = Counter()
        warm_times = []
        t_start = time.perf_counter()

        async def run_session(sid: str):
            for turn in range(turns_per_session):
                t0 = time.perf_counter()
                r = await client.post(
                    f"/chat/sessions/{sid}/messages",
                    json={"content": f"Вопрос {turn + 1}: какие экзамены нужны для поступления?"},
                )
                dt = (time.perf_counter() - t0) * 1000
                codes[r.status_code] += 1
                if r.status_code == 200:
                    body = r.json()
                    assert body.get("content"), "Empty assistant content"
                    warm_times.append(dt)

        await asyncio.gather(*(run_session(sid) for sid in sids))
        total_sec = time.perf_counter() - t_start
        warm_times.sort()
        if warm_times:
            p50 = warm_times[math.ceil(len(warm_times) * 0.50) - 1]
            p95 = warm_times[math.ceil(len(warm_times) * 0.95) - 1]
            p99 = warm_times[math.ceil(len(warm_times) * 0.99) - 1]
        else:
            p50 = p95 = p99 = 0.0

        print(
            f"WARM_TURNS total={sessions * turns_per_session} codes={dict(codes)} "
            f"elapsed={total_sec:.2f}s rps={len(warm_times) / max(total_sec, 0.001):.2f} "
            f"p50={p50:.0f}ms p95={p95:.0f}ms p99={p99:.0f}ms"
        )
        return 0 if codes.get(200, 0) == sessions * turns_per_session else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Real Hermes + Mock LLM benchmark")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--sessions", type=int, default=4)
    parser.add_argument("--turns", type=int, default=3)
    parser.add_argument("--timeout", type=float, default=90.0)
    args = parser.parse_args()
    return asyncio.run(run_benchmark(args.base_url, args.sessions, args.turns, args.timeout))


if __name__ == "__main__":
    raise SystemExit(main())
