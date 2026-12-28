"""Validate alert settings and deploy an immutable configuration on the WSL host."""
import argparse
from decimal import Decimal
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
from string import Template
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "generated"
FILES = ("detectors.rules.yml", "alertmanager.yml")
DEFAULTS = dict(
    PERF_WINDOW="5m", PERF_DURATION="1m", LLM_P95_SECONDS="30",
    LLM_MIN_REQUESTS="20", LLM_DOWN_MIN_REQUESTS="5", LLM_ERROR_RATE_THRESHOLD="0.10",
    HTTP_P95_SECONDS="45", HTTP_MIN_REQUESTS="50", HTTP_INFLIGHT_THRESHOLD="100",
    TRAFFIC_RPS_THRESHOLD="20", TRAFFIC_WINDOW="2m", TRAFFIC_DURATION="2m",
    ERROR_RATE_THRESHOLD="0.05", ERROR_MIN_REQUESTS="100", ERROR_WINDOW="5m",
    ERROR_DURATION="1m", AGENT_DOWN_DURATION="1m", EVALUATION_INTERVAL="30s",
    ALERT_GROUP_WAIT="10s", ALERT_GROUP_INTERVAL="1m", ALERT_REPEAT_INTERVAL="4h",
    AUTO_INVESTIGATE="0", AI_INVESTIGATION_COOLDOWN="300",
)
for event in ("TOOL_LOOP", "SPAM", "TOKEN_BUDGET", "TERMINATION"):
    DEFAULTS[event + "_WINDOW"] = "5m"
    DEFAULTS[event + "_THRESHOLD"] = "1"

PROFILES = {
    "production": {},
    "development": dict(TRAFFIC_RPS_THRESHOLD="2", TRAFFIC_DURATION="30s",
                        ERROR_MIN_REQUESTS="10", ALERT_GROUP_WAIT="5s"),
    "admission": dict(TRAFFIC_RPS_THRESHOLD="60", ERROR_MIN_REQUESTS="200",
                      SPAM_THRESHOLD="10", TERMINATION_THRESHOLD="5"),
}


def settings(text):
    custom = {}
    for i, raw in enumerate(text.splitlines(), 1):
        line = raw.partition("#")[0].strip()
        if not line:
            continue
        key, sep, value = line.partition("=")
        key = key.strip()
        if not sep or key in custom or (key != "PROFILE" and key not in DEFAULTS):
            raise ValueError(f"Invalid or duplicate setting on line {i}")
        custom[key] = value.strip()
    profile = custom.pop("PROFILE", "production")
    if profile not in PROFILES:
        raise ValueError("Unknown PROFILE")
    cfg = DEFAULTS | PROFILES[profile] | custom
    if "AUTO_INVESTIGATE" in os.environ:
        cfg["AUTO_INVESTIGATE"] = os.environ["AUTO_INVESTIGATE"]
    seconds = {}
    for key, value in cfg.items():
        if key in ("ERROR_RATE_THRESHOLD", "LLM_ERROR_RATE_THRESHOLD"):
            if not re.fullmatch(r"0\.[0-9]{1,6}", value) or Decimal(value) == 0:
                raise ValueError(key)
        elif key == "AUTO_INVESTIGATE":
            if value.lower() not in ("0", "1", "true", "false"):
                raise ValueError(key)
            cfg[key] = "1" if value.lower() in ("true", "1") else "0"
        elif DEFAULTS[key][-1] in "smh":
            if not re.fullmatch(r"[1-9][0-9]{0,5}[smh]", value):
                raise ValueError(key)
            n = int(value[:-1]) * {"s": 1, "m": 60, "h": 3600}[value[-1]]
            seconds[key] = n
            if key.endswith("_WINDOW") and not 90 <= n <= 86400:
                raise ValueError(key + " must be between 90s and 24h")
        elif not re.fullmatch(r"[1-9][0-9]{0,8}", value):
            raise ValueError(key)
    if max(int(cfg[key]) for key in ("LLM_P95_SECONDS", "HTTP_P95_SECONDS")) >= 600:
        raise ValueError("Latency thresholds must be below 600 seconds")
    if int(cfg["LLM_DOWN_MIN_REQUESTS"]) > int(cfg["LLM_MIN_REQUESTS"]):
        raise ValueError("LLM_DOWN_MIN_REQUESTS cannot exceed LLM_MIN_REQUESTS")
    if not 10 <= seconds["EVALUATION_INTERVAL"] <= 300:
        raise ValueError("EVALUATION_INTERVAL must be 10s to 5m")
    if seconds["ALERT_REPEAT_INTERVAL"] % seconds["ALERT_GROUP_INTERVAL"]:
        raise ValueError("ALERT_REPEAT_INTERVAL must be a multiple of ALERT_GROUP_INTERVAL")
    if int(cfg["AI_INVESTIGATION_COOLDOWN"]) < 60:
        raise ValueError("AI_INVESTIGATION_COOLDOWN must be at least 60 seconds")
    cfg["ERROR_PERCENT"] = format((Decimal(cfg["ERROR_RATE_THRESHOLD"]) * 100).normalize(), "f")
    for name in ("TOOL_LOOP", "SPAM", "TOKEN_BUDGET", "TERMINATION"):
        threshold = cfg[name + "_THRESHOLD"]
        cfg[name + "_CONDITION"] = "> 0" if threshold == "1" else ">= " + threshold
    return cfg


def render(cfg):
    return {name: Template((HERE / (name + ".tpl")).read_text()).substitute(cfg)
            for name in FILES}


def validate(path):
    for image, tool, args in [
        ("prom/prometheus:latest", "promtool", ["check", "rules", "/config/" + FILES[0]]),
        ("prom/alertmanager:v0.28.1", "amtool", ["check-config", "/config/" + FILES[1]]),
    ]:
        subprocess.run(["docker", "run", "--rm", "--network", "none", "-v",
                        f"{path}:/config:ro", "--entrypoint", "/bin/" + tool, image, *args],
                       check=True)


def deploy(params, full=False):
    services = [] if full else ["--no-deps", "prometheus", "alertmanager", "receiver"]
    compose = ["docker", "compose", "-f", "compose.yaml", "-f", "compose.access.yaml",
                    "-f", "compose.private.yaml", "--profile", "ai"]
    subprocess.run(compose + ["up", "-d",
                    "--wait", "--wait-timeout", "180", *services],
                   cwd=ROOT, env=os.environ | params, check=True)


    subprocess.run(compose + ["exec", "-T", "receiver", "python", "/gateway/check_alerts.py"],
                   cwd=ROOT, env=os.environ | params, check=True)


def apply(path, cfg, full):
    version = hashlib.sha256(b"".join((path / n).read_bytes() for n in FILES)).hexdigest()[:20]
    dest = OUT / version
    if not dest.exists():
        path.rename(dest)
    elif any((dest / n).read_bytes() != (path / n).read_bytes() for n in FILES):
        raise ValueError("Stored configuration changed unexpectedly")
    params = {"ALERT_DIR": "./alerts/generated/" + version,
              "AUTO_INVESTIGATE": cfg["AUTO_INVESTIGATE"],
              "AI_INVESTIGATION_COOLDOWN": cfg["AI_INVESTIGATION_COOLDOWN"]}
    current = OUT / "active.json"
    previous = json.loads(current.read_text()) if current.exists() else None
    try:
        deploy(params, full)
        tmp = current.with_suffix(".tmp")
        tmp.write_text(json.dumps(params))
        tmp.replace(current)
    except (OSError, subprocess.CalledProcessError, KeyboardInterrupt):
        if previous:
            old = OUT / Path(previous["ALERT_DIR"]).name / FILES[0]
            def rules(file):
                return set(re.findall(r"- alert: (\w+)", file.read_text()))
            if old.is_file() and rules(old) == rules(dest / FILES[0]):
                print("Restoring previous alert configuration")
                try:
                    deploy(previous)
                except (OSError, subprocess.CalledProcessError) as rollback:
                    print(f"Rollback failed: {rollback}")
            else:
                print("Previous rules incompatible with receiver. Keeping the new rule set.")
                deploy(params)
        raise


def main():
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply", action="store_true")
    group.add_argument("--start", action="store_true")
    args = parser.parse_args()
    env = ROOT / ".env.alerts"
    if not env.exists():
        shutil.copyfile(ROOT / ".env.alerts.example", env)
    cfg = settings(env.read_text(encoding="utf-8-sig"))
    OUT.mkdir(exist_ok=True)
    with (OUT / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        with tempfile.TemporaryDirectory(dir=OUT) as folder:
            path = Path(folder)
            path.chmod(0o755)
            for name, data in render(cfg).items():
                (path / name).write_text(data)
                (path / name).chmod(0o644)
            validate(path)
            if args.apply or args.start:
                apply(path, cfg, args.start)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, subprocess.CalledProcessError) as exc:
        raise SystemExit(str(exc))
