"""Automated chaos suite verifying graceful degradation across Redis, PostgreSQL, and monitoring."""
import argparse
import concurrent.futures
import subprocess
import time
from urllib.error import HTTPError
from urllib.request import urlopen


def _docker(*args: str) -> None:
    subprocess.run(["docker", *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _get_status(url: str, timeout: float = 5.0) -> int:
    try:
        with urlopen(url, timeout=timeout) as r:
            return r.status
    except HTTPError as e:
        return e.code
    except Exception:
        return 0


def test_monitoring_outage(base_url: str, containers: list[str]) -> bool:
    existing = [
        c for c in containers
        if subprocess.run(["docker", "inspect", c], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode == 0
    ]
    if not existing:
        print("SKIP monitoring chaos: no monitoring containers found")
        return True
    try:
        _docker("stop", *existing)
        statuses: dict[int, int] = {}
        with concurrent.futures.ThreadPoolExecutor(max_workers=20) as ex:
            for code in ex.map(lambda _: _get_status(base_url + "/ready"), range(100)):
                statuses[code] = statuses.get(code, 0) + 1
        ok = statuses == {200: 100}
        print(f"CHAOS monitoring ({len(existing)} stopped): statuses={statuses} -> {'PASS' if ok else 'FAIL'}")
        return ok
    finally:
        _docker("start", *existing)


def test_postgres_outage_and_recovery(base_url: str, pg_container: str) -> bool:
    if subprocess.run(["docker", "inspect", pg_container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        print(f"SKIP postgres chaos: container {pg_container} not found")
        return True
    try:
        _docker("stop", pg_container)
        time.sleep(1.5)
        down_code = _get_status(base_url + "/ready", timeout=5.0)
        _docker("start", pg_container)
        recovered = False
        for _ in range(30):
            if _get_status(base_url + "/ready", timeout=3.0) == 200:
                recovered = True
                break
            time.sleep(1.0)
        ok = down_code == 503 and recovered
        print(f"CHAOS postgres: during_outage={down_code} recovered_200={recovered} -> {'PASS' if ok else 'FAIL'}")
        return ok
    finally:
        subprocess.run(["docker", "start", pg_container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_redis_outage_and_recovery(base_url: str, redis_container: str) -> bool:
    if subprocess.run(["docker", "inspect", redis_container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).returncode != 0:
        print(f"SKIP redis chaos: container {redis_container} not found (single-replica mode)")
        return True
    try:
        _docker("stop", redis_container)
        time.sleep(1.0)
        code = _get_status(base_url + "/ready", timeout=5.0)
        ok = code == 200
        print(f"CHAOS redis: during_outage_ready={code} -> {'PASS' if ok else 'FAIL'}")
        return ok
    finally:
        subprocess.run(["docker", "start", redis_container], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def main() -> int:
    parser = argparse.ArgumentParser(description="Fault-tolerance chaos checks for MAI-Agent")
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--postgres", default="monitoring-lambda-postgres-1")
    parser.add_argument("--redis", default="monitoring-lambda-redis-1")
    parser.add_argument(
        "--target",
        choices=("all", "monitoring", "postgres", "redis"),
        default="all",
    )
    args = parser.parse_args()

    monitoring_containers = [
        "monitoring-lab-prometheus-1",
        "monitoring-lab-grafana-1",
        "monitoring-lab-alertmanager-1",
        "monitoring-lab-receiver-1",
        "monitoring-lab-holmes-proxy-1",
        "monitoring-lab-cadvisor-1",
        "monitoring-lambda-alloy-1",
        "monitoring-lambda-loki-1",
    ]

    ok = True
    if args.target in ("all", "monitoring"):
        ok = test_monitoring_outage(args.base_url, monitoring_containers) and ok
    if args.target in ("all", "postgres"):
        ok = test_postgres_outage_and_recovery(args.base_url, args.postgres) and ok
    if args.target in ("all", "redis"):
        ok = test_redis_outage_and_recovery(args.base_url, args.redis) and ok
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
