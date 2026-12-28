"""Register the public terminal client on an existing local development realm."""
import json
import os
import sys
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

base = 'http://127.0.0.1:8080'
realm = json.loads(Path(__file__).with_name('mai-monitoring-realm.json').read_text())
client = realm['clients'][0]
env = dict(line.split('=', 1) for line in
           (Path.home()/'.config/mai-monitoring/keycloak.env').read_text().splitlines())
data = urlencode(dict(client_id='admin-cli', grant_type='password', username=env['KC_BOOTSTRAP_ADMIN_USERNAME'],
                      password=env['KC_BOOTSTRAP_ADMIN_PASSWORD'])).encode()
with urlopen(base+'/realms/master/protocol/openid-connect/token', data, timeout=10) as response:
    token = json.load(response)['access_token']
headers = {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'}
url = base+'/admin/realms/mai-monitoring/clients'
with urlopen(Request(url+'?clientId=monitoring-cli', headers=headers), timeout=10) as response:
    existing = json.load(response)

root = base + "/admin/realms/mai-monitoring"


def admin(path, body=None, method="GET"):
    payload = None if body is None else json.dumps(body).encode()
    with urlopen(Request(root + path, payload, headers, method=method), timeout=10) as response:
        raw = response.read()
        return json.loads(raw) if raw else None


def changes():
    current = admin("")
    roles = {role["name"] for role in admin("/roles")}
    missing = [r for r in realm["roles"]["realm"] if r["name"] not in roles]
    fields = {k: v for k, v in realm.items() if k not in ("clients", "roles", "realm", "enabled")}
    for key in ("eventsListeners", "enabledEventTypes"):
        fields[key] = sorted(set(fields[key]) | set(current.get(key) or []))
        current[key] = sorted(current.get(key) or [])
    patch = {k: v for k, v in fields.items() if current.get(k) != v}
    return current, patch, missing


current, patch, missing = changes()
print("Realm settings to update:", sorted(patch), "Missing roles:", [r["name"] for r in missing])
if "--preview" in sys.argv:
    sys.exit(0)
if "--migrate" in sys.argv and (patch or missing):
    os.umask(0o077)
    backup = Path.home() / ".config/mai-monitoring/realm-before-021.json"
    if not backup.exists():
        with backup.open("x") as output:
            json.dump({k: current.get(k) for k in patch}, output)
    if patch:
        admin("", {"realm": realm["realm"], **patch}, "PUT")
    for role in missing:
        admin("/roles", role, "POST")
    _, pending, missing = changes()
    if pending or missing:
        raise SystemExit(f"Realm migration incomplete: {sorted(pending)}, {missing}")

if existing:
    print("Existing client left unchanged")
else:
    with urlopen(Request(url, json.dumps(client).encode(), headers), timeout=10) as response:
        print('Registered monitoring-cli', response.status)
