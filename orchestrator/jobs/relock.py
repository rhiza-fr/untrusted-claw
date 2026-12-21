"""Relock job: point a uv.lock resolved through devpi back at PyPI.

In the sandboxes uv resolves through devpi, so uv lock writes devpi URLs. This
keeps every [[package]] block whose name and version did not change exactly as
in the old lock, and for the changed ones swaps each devpi file URL for PyPI's
by its sha256 (PyPI JSON API). Runs in job-relock: no git, PyPI JSON only.
Usage: relock.py OLD NEW OUT. Prints CLAW_RESULT {"kept", "rewritten"}.
"""

import json
import re
import sys
import tomllib
import urllib.request
from pathlib import Path

DEVPI = "http://host.openshell.internal:3141/"
SEP = "\n[[package]]\n"
FILE = re.compile(r'url = "(' + re.escape(DEVPI) + r'[^"]+)", hash = "sha256:([0-9a-f]+)"')


def blocks(text):
    head, *rest = text.split(SEP)
    keyed = {}
    for b in rest:
        m = re.match(r'name = "([^"]+)"\nversion = "([^"]+)"', b)
        keyed[(m.group(1), m.group(2)) if m else b] = b
    return head, rest, keyed


def pypi_urls(name, version):
    with urllib.request.urlopen(f"https://pypi.org/pypi/{name}/{version}/json", timeout=30) as r:
        return {u["digests"]["sha256"]: u["url"] for u in json.load(r)["urls"]}


def main(old_path, new_path, out_path):
    old, new = Path(old_path).read_text(), Path(new_path).read_text()
    registry = re.search(r'registry = "([^"]+)"', old).group(1)
    _, _, old_blocks = blocks(old)
    head, new_list, _ = blocks(new)
    kept = rewritten = 0
    out = []
    for b in new_list:
        m = re.match(r'name = "([^"]+)"\nversion = "([^"]+)"', b)
        key = (m.group(1), m.group(2)) if m else None
        if key in old_blocks and DEVPI in b:
            out.append(old_blocks[key])
            kept += 1
            continue
        if DEVPI in b:
            urls = pypi_urls(*key)
            b = FILE.sub(lambda f, urls=urls: f'url = "{urls[f.group(2)]}", hash = "sha256:{f.group(2)}"', b)
            b = re.sub(r'registry = "' + re.escape(DEVPI) + r'[^"]*"', f'registry = "{registry}"', b)
            rewritten += 1
        out.append(b)
    text = SEP.join([head, *out])
    if DEVPI in text:
        sys.exit("devpi URLs left after relock")
    tomllib.loads(text)
    Path(out_path).write_text(text)
    print("CLAW_RESULT " + json.dumps({"kept": kept, "rewritten": rewritten}))


if __name__ == "__main__":
    main(*sys.argv[1:4])
