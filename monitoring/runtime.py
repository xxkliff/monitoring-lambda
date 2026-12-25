"""Keep lab credentials in the Compose process, never print resolved configuration."""
import json
import os
import subprocess
import sys


def values(container, names):
    result = subprocess.run(['docker','inspect',container], capture_output=True)
    if result.returncode:
        return {}
    items = json.loads(result.stdout)[0]['Config']['Env']
    return {k: v for k,v in (item.split('=',1) for item in items) if k in names and v}


def compose(cmd, service, container, names):
    def resolve():
        return json.loads(subprocess.check_output([*cmd, 'config', '--format', 'json']))
    cfg = resolve()['services'][service]['environment']
    old = values(container, names)
    if service == 'holmes':
        for name in names:
            if os.environ.get(name):
                cfg[name] = os.environ[name]
        creds = {k: cfg.get(k) or old.get(k) for k in names}
        if not all(creds.values()):
            raise SystemExit('Configure MAI_API_KEY and GRAFANA_API_KEY in monitoring/.env.holmes')
        # Override only when necessary, using stdin instead of a file.
        if any(creds[k] != resolve()['services'][service]['environment'].get(k) for k in names):
            override = {'services': {service: {'environment': creds}}}
            subprocess.run([*cmd, '-f', '-', 'up', '-d'], input=json.dumps(override).encode(), check=True)
            return
    for name in names:
        if not cfg.get(name) and name in old:
            os.environ[name] = old[name]
    cfg = resolve()['services'][service]['environment']
    if any(not cfg.get(k) for k in names):
        raise SystemExit('Configure ' + service + ' credentials before starting the MVP')
    subprocess.run([*cmd, 'up','-d'],check=True)


if __name__ == '__main__':
    mode = sys.argv[1]
    if mode == 'app':
        compose(sys.argv[2:], 'backend','mai-agent-backend-1', ['LLM_API_KEY'])
    elif mode == 'mon':
        compose(sys.argv[2:], 'holmes','monitoring-lab-holmes-1',['MAI_API_KEY','GRAFANA_API_KEY'])
