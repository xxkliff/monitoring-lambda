"""Create a Grafana Viewer service account; save its token without printing it."""
import base64
import getpass
import json
from pathlib import Path
import urllib.error
import urllib.request


def main():
    store = Path.home() / ".config/mai-monitoring/secrets"
    target = store / "grafana_api_key"
    if target.exists():
        print("Grafana token is already configured; no changes.")
        return
    if not store.is_dir():
        raise SystemExit("Prepare the local secret directory first")
    password = getpass.getpass("Grafana admin password: ")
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
    with target.open("x") as output:
        target.chmod(0o600)
        output.write(token)
    req = urllib.request.Request("http://localhost:3000/api/search?type=dash-db",
                                 headers={"Authorization": "Bearer " + token})
    with urllib.request.urlopen(req, timeout=20) as response:
        dashboards = json.load(response)
    print(f"Grafana Viewer access ready. Visible dashboards: {len(dashboards)}. Token saved privately.")


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"Grafana HTTP {exc.code}. Enter the current admin password.")
