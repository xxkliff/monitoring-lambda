"""Create a Grafana Viewer service account; save its token without printing it."""
import argparse
import base64
import getpass
import json
from pathlib import Path
import urllib.error
import urllib.request


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--default-password", action="store_true")
    args = parser.parse_args()
    env_file = Path(__file__).resolve().parents[1] / ".env.holmes"
    text = env_file.read_text(encoding="utf-8")
    if any(line.startswith("GRAFANA_API_KEY=") and line.partition("=")[2].strip()
           for line in text.splitlines()):
        print("Grafana token is already configured; no changes.")
        return
    password = "admin" if args.default_password else getpass.getpass("Grafana admin password: ")
    auth = base64.b64encode(f"admin:{password}".encode()).decode()

    def api(path, data=None):
        req = urllib.request.Request(
            "http://localhost:3000/api/" + path,
            data=json.dumps(data).encode() if data is not None else None,
            headers={"Authorization": "Basic " + auth, "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=20) as response:
            return json.load(response)

    accounts = api("serviceaccounts/search?query=holmes-monitoring")
    account = next((a for a in accounts["serviceAccounts"] if a["name"] == "holmes-monitoring"), None)
    if account is None:
        account = api("serviceaccounts", {"name": "holmes-monitoring", "role": "Viewer"})
    if account["role"] != "Viewer":
        raise RuntimeError("Existing account is not Viewer; refusing to reuse it")
    import time
    token = api(f"serviceaccounts/{account['id']}/tokens",
                {"name": f"monitoring-lab-{int(time.time())}"})["key"]
    lines = [line for line in text.splitlines() if not line.startswith("GRAFANA_API_KEY=")]
    lines.append("GRAFANA_API_KEY=" + token)
    env_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    req = urllib.request.Request("http://localhost:3000/api/search?type=dash-db",
                                 headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=20) as response:
        dashboards = json.load(response)
    print(f"Grafana Viewer access ready. Visible dashboards: {len(dashboards)}. Token saved privately.")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"Grafana HTTP {exc.code}. Run again without --default-password and enter the current admin password.")
