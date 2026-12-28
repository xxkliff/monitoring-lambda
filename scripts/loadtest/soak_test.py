"""Sustained memory-leak soak test for MAI-Agent backend container.

Drives steady concurrent HTTP load while sampling backend container memory
to confirm bounded memory usage and absence of leaks after warm-up.
"""
import argparse
import concurrent.futures
import re
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import urlopen


def _parse_mem_mib(raw: str) -> float:
    m = re.match(r"([0-9.]+)\s*(KiB|MiB|GiB|kB|MB|GB)", raw.strip())
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2)
    factors = {"KiB": 1 / 1024, "kB": 1 / 1000, "MiB": 1.0, "MB": 1.0, "GiB": 1024.0, "GB": 1000.0}
    return val * factors[unit]


def sample_mem_mib(container: str) -> float:
    out = subprocess.check_output(
        ["docker", "stats", "--no-stream", "--format", "{{.MemUsage}}", container],
        text=True,
    ).strip()
    used = out.split("/", 1)[0].strip()
    return _parse_mem_mib(used)


def run_soak(base_url: str, container: str, duration: int, workers: int, sample_interval: int, max_growth_mb: float) -> int:
    samples: list[tuple[int, float]] = []
    total_reqs = 0
    errors_5xx = 0
    stop_at = time.monotonic() + duration
    next_sample = time.monotonic()
    start_ts = time.monotonic()

    def hit_once() -> int:
        try:
            with urlopen(base_url + "/ready", timeout=5) as r:
                return r.status
        except HTTPError as e:
            return e.code
        except Exception:
            return 599

    with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as ex:
        while time.monotonic() < stop_at:
            now = time.monotonic()
            if now >= next_sample:
                mem = sample_mem_mib(container)
                elapsed = int(now - start_ts)
                samples.append((elapsed, mem))
                print(f"SOAK t={elapsed:4d}s mem={mem:.1f}MiB reqs={total_reqs} err5xx={errors_5xx}", flush=True)
                next_sample = now + sample_interval

            futs = [ex.submit(hit_once) for _ in range(workers)]
            for f in futs:
                code = f.result()
                total_reqs += 1
                if code >= 500:
                    errors_5xx += 1
            time.sleep(0.1)

    end_mem = sample_mem_mib(container)
    samples.append((int(time.monotonic() - start_ts), end_mem))
    # Compare post-warmup baseline (2nd sample if available) vs final sample.
    baseline = samples[min(1, len(samples) - 1)][1]
    growth = end_mem - baseline
    print(
        f"SOAK_SUMMARY duration={duration}s reqs={total_reqs} err5xx={errors_5xx} "
        f"baseline={baseline:.1f}MiB final={end_mem:.1f}MiB growth={growth:+.1f}MiB limit={max_growth_mb:.1f}MiB"
    )
    return 0 if (errors_5xx == 0 and growth <= max_growth_mb) else 1


def main() -> int:
    parser = argparse.ArgumentParser(description="Sustained memory soak test")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--container", default="monitoring-lambda-backend-1")
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--workers", type=int, default=20)
    parser.add_argument("--interval", type=int, default=15)
    parser.add_argument("--max-growth-mb", type=float, default=64.0)
    args = parser.parse_args()
    return run_soak(args.base_url, args.container, args.duration, args.workers, args.interval, args.max_growth_mb)


if __name__ == "__main__":
    raise SystemExit(main())
