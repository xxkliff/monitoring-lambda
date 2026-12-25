"""Register the public terminal client on an existing local development realm."""
import json
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

base = 'http://127.0.0.1:8080'
realm = json.loads(Path(__file__).with_name('mai-monitoring-realm.json').read_text())
client = realm['clients'][0]
env = dict(line.split('=', 1) for line in
           (Path.home()/'.config/mai-monitoring/keycloak.env').read_text().splitlines())
data = urlencode(dict(client_id='admin-cli', grant_type='password', username='admin',
                      password=env['KC_BOOTSTRAP_ADMIN_PASSWORD'])).encode()
with urlopen(base+'/realms/master/protocol/openid-connect/token', data, timeout=10) as response:
    token = json.load(response)['access_token']
headers = {'Authorization': 'Bearer '+token, 'Content-Type': 'application/json'}
url = base+'/admin/realms/mai-monitoring/clients'
with urlopen(Request(url+'?clientId=monitoring-cli', headers=headers), timeout=10) as response:
    existing = json.load(response)
if existing:
    print("Existing client left unchanged")
else:
    with urlopen(Request(url, json.dumps(client).encode(), headers), timeout=10) as response:
        print('Registered monitoring-cli', response.status)
