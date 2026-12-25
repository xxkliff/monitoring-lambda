"""Provision the local Grafana OIDC client without storing secrets in Git."""
import json
import os
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen

os.umask(0o077)
config = Path.home() / '.config/mai-monitoring'
env = dict(line.split('=', 1) for line in (config / 'keycloak.env').read_text().splitlines())
host = 'http://127.0.0.1:8080'
data = urlencode(dict(client_id='admin-cli', grant_type='password', username=env['KC_BOOTSTRAP_ADMIN_USERNAME'],
                      password=env['KC_BOOTSTRAP_ADMIN_PASSWORD'])).encode()
with urlopen(host+'/realms/master/protocol/openid-connect/token', data, timeout=10) as response:
    headers = {'Authorization': 'Bearer '+json.load(response)['access_token'], 'Content-Type': 'application/json'}
root = host + '/admin/realms/mai-monitoring'
url = root + '/clients'
client = dict(clientId='mai-grafana', protocol='openid-connect', publicClient=False,
              standardFlowEnabled=True, directAccessGrantsEnabled=False, implicitFlowEnabled=False,
              serviceAccountsEnabled=False, attributes={'pkce.code.challenge.method':'S256'},
              redirectUris=['http://localhost:3000/login/generic_oauth'],
              defaultClientScopes=['profile','email','roles'],
              protocolMappers=[dict(name='monitoring-roles',protocol='openid-connect',
                  protocolMapper='oidc-usermodel-realm-role-mapper',
                  config={'claim.name':'monitoring_roles','multivalued':'true','jsonType.label':'String',
                          'id.token.claim':'true','access.token.claim':'true','userinfo.token.claim':'true'})])


def fetch(path):
    with urlopen(Request(path, headers=headers), timeout=10) as response:
        return json.load(response)


existing = fetch(url + '?clientId=mai-grafana')
if not existing:
    with urlopen(Request(url, json.dumps(client).encode(), headers), timeout=10) as response:
        assert response.status == 201
    existing = fetch(url + '?clientId=mai-grafana')
item = existing[0]
if item['redirectUris'] != client['redirectUris'] or item['publicClient']:
    raise SystemExit('Unexpected Grafana client settings')
secret = fetch(url + '/' + item['id'] + '/client-secret')['value']
path = config / 'grafana.env'
path.write_text('GF_AUTH_GENERIC_OAUTH_CLIENT_SECRET=' + secret + '\n')
path.chmod(0o600)
print('Grafana client ready')
