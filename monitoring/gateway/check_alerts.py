"""Read-only readiness check from the internal monitoring network."""
import json
import time
from urllib.request import urlopen

from receiver import NAMES

for attempt in range(30):
    try:
        with urlopen("http://alertmanager:9093/-/ready", timeout=2):
            pass
        with urlopen("http://prometheus:9090/api/v1/rules", timeout=2) as response:
            groups = json.load(response)["data"]["groups"]
        names = {rule["name"] for group in groups for rule in group["rules"]}
        if names == NAMES:
            print("Alertmanager ready, all registered rules loaded")
            break
    except OSError:
        pass
    time.sleep(1)
else:
    raise SystemExit("Alerting stack failed readiness check")
