"""A two-step worker for the README walkthrough. Only reads fixed local files."""

import json
import sys
from pathlib import Path

job = json.load(sys.stdin)
paths = {"guide": "README.md", "licence": "LICENSE"}
path = paths.get(job["project"])
if not path or job["goal"] != "Check document":
    reply = {"outcome": "waiting", "note": "Expected the guide or licence example task"}
elif not job["checkpoint"]:
    reply = {
        "outcome": "more",
        "checkpoint": "located",
        "note": f"Found mapping for {path}",
    }
else:
    words = Path(path).read_text(encoding="utf8").split()
    reply = {
        "outcome": "done" if words else "waiting",
        "note": f"{path} contains {len(words)} words",
    }
print(json.dumps(reply))
