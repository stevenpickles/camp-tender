"""Print one version's CHANGELOG.md entry; fail if it is missing or empty."""

import re
import sys
from pathlib import Path


def entry(changelog: str, version: str) -> str:
    match = re.search(
        rf"^## \[{re.escape(version)}\][^\n]*\n(.*?)(?=^## |\Z)",
        changelog,
        re.MULTILINE | re.DOTALL,
    )
    if not match or not match.group(1).strip():
        raise SystemExit(f"CHANGELOG.md has no entry for {version}")
    return match.group(1).strip()


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: release_notes.py X.Y.Z")
    print(entry(Path("CHANGELOG.md").read_text(encoding="utf-8"), sys.argv[1]))
