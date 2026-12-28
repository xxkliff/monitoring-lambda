"""Prepare local Compose secrets. Never copy keys from docker inspect on startup."""
import os
from pathlib import Path
import secrets

STORE = Path.home() / ".config/mai-monitoring/secrets"


def prepare(*, bootstrap=False):
    os.umask(0o077)
    STORE.mkdir(mode=0o700, parents=True, exist_ok=True)
    STORE.chmod(0o700)
    for key in ("metrics_token", "grafana_bootstrap", "receiver_token", "holmes_proxy_token", "access_metrics"):
        path = STORE / key
        if not path.exists():
            with path.open("x") as stream:
                stream.write(secrets.token_hex(32))
        if len(path.read_text().strip()) < 32:
            raise SystemExit("Invalid secret file: " + key)
        # Grafana and Prometheus use different unprivileged UIDs. The enclosing
        # 0700 directory stays on the host; only individual files are mounted.
        path.chmod(0o444)
    names = ["LLM_API_KEY", "MAI_API_KEY"]
    if not bootstrap:
        names.append("GRAFANA_API_KEY")
    for name in names:
        path = STORE / name.lower()
        value = os.environ.get(name, "").strip()
        if value:
            tmp = STORE / (name + "." + secrets.token_hex(8))
            with tmp.open("x") as stream:
                stream.write(value)
            tmp.replace(path)
        if not path.is_file() or not path.read_text().strip():
            raise SystemExit(f"Set {name} privately before starting the MVP")
        path.chmod(0o600)


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--bootstrap", action="store_true")
    prepare(bootstrap=parser.parse_args().bootstrap)
