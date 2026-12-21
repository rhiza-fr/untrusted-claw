"""Relax a .python-version that pins a patch release the sandbox image does not have.

3.12.2 becomes 3.12 when uv finds no 3.12.2 but does find another 3.12. Sandboxes cannot
download Pythons, so with the exact pin every uv command in the repo fails. The fix job
commits the change; check.py only applies it to its own checkout, so that main gets test
results to compare the branch with. Prints CLAW_RESULT {} or {"pin": [old, new]}.
"""

import json
import re
import subprocess
import sys
from pathlib import Path


def installed(version):
    return subprocess.run(["uv", "python", "find", "--no-project", version], check=False,
                          capture_output=True).returncode == 0


def relax(repo):
    """Returns [old, new] when the pin was changed, else None."""
    path = Path(repo) / ".python-version"
    pin = path.read_text().strip() if path.is_file() and not path.is_symlink() else ""
    m = re.fullmatch(r"(\d+\.\d+)\.\d+", pin)
    if not m or installed(pin) or not installed(m[1]):
        return None
    path.write_text(m[1] + "\n")
    return [pin, m[1]]


if __name__ == "__main__":
    changed = relax(sys.argv[1])
    print("CLAW_RESULT " + json.dumps({"pin": changed} if changed else {}))
