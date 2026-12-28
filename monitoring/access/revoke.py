"""Immediate subject token revocation helper for monitoring Access API.

Atomically updates revoked_subjects.json read by monitoring/gateway/api.py so
already-issued JWTs for a compromised employee or admin are rejected immediately.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import time


DEFAULT_FILE = Path(os.getenv("REVOKED_SUBJECTS_FILE", "/data/revoked_subjects.json"))


def load_revocations(path: Path) -> dict[str, int]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("Revocation store must be a JSON object")
    return {str(k): int(v) for k, v in raw.items()}


def save_revocations(path: Path, data: dict[str, int]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    try:
        tmp.chmod(0o640)
    except OSError:
        pass
    tmp.replace(path)


def revoke_subject(path: Path, subject: str, *, now: int | None = None) -> int:
    subject = subject.strip()
    if not subject:
        raise ValueError("Subject cannot be empty")
    cutoff = int(time.time()) if now is None else int(now)
    data = load_revocations(path)
    data[subject] = max(cutoff, data.get(subject, 0))
    save_revocations(path, data)
    return data[subject]


def clear_subject(path: Path, subject: str) -> bool:
    data = load_revocations(path)
    if subject not in data:
        return False
    del data[subject]
    save_revocations(path, data)
    return True


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Manage immediate JWT revocations for access-api")
    parser.add_argument("--file", type=Path, default=DEFAULT_FILE)
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_rev = sub.add_parser("revoke", help="Revoke all access tokens issued up to now for subject")
    p_rev.add_argument("subject", help="Keycloak user subject UUID (sub claim)")

    p_clr = sub.add_parser("clear", help="Remove subject from revocation list")
    p_clr.add_argument("subject", help="Keycloak user subject UUID")

    sub.add_parser("list", help="List revoked subjects (hashed)")

    args = parser.parse_args(argv)
    if args.cmd == "revoke":
        cutoff = revoke_subject(args.file, args.subject)
        print(json.dumps({
            "event": "access.revoked",
            "subject": sha256(args.subject.encode()).hexdigest()[:24],
            "cutoff_unix": cutoff,
        }))
        return 0
    if args.cmd == "clear":
        removed = clear_subject(args.file, args.subject)
        print(json.dumps({
            "event": "access.revocation_cleared",
            "subject": sha256(args.subject.encode()).hexdigest()[:24],
            "removed": removed,
        }))
        return 0
    data = load_revocations(args.file)
    for subject, cutoff in sorted(data.items()):
        print(json.dumps({
            "subject": sha256(subject.encode()).hexdigest()[:24],
            "cutoff_unix": cutoff,
        }))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
