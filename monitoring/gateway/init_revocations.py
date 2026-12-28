"""Initialize only once. A lost revocation file must not silently reactivate tokens."""
import json
import os
from pathlib import Path

path = Path(os.getenv("REVOKED_SUBJECTS_FILE", "/revocations/revoked_subjects.json"))
marker = path.with_suffix(".initialized")
if not marker.exists() and not path.exists():
    with path.open("x") as stream:
        stream.write("{}")
data = json.loads(path.read_text())
if not isinstance(data, dict) or any(type(v) is not int or v < 0 for v in data.values()):
    raise SystemExit("Invalid revocation data")
marker.touch(exist_ok=True)
