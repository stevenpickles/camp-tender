"""Print one version's CHANGELOG.md entry; fail if it is missing or empty.

A release candidate, such as 0.2.0rc1, gets the entry of the release it leads to, 0.2.0:
the release branch closes that entry before its first candidate is tagged.
"""

import re
import sys
from pathlib import Path


def entry(changelog: str, version: str) -> str:
    version = re.sub(r"rc[1-9][0-9]*$", "", version)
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
        raise SystemExit("usage: release_notes.py X.Y.Z[rcN]")
    print(entry(Path("CHANGELOG.md").read_text(encoding="utf-8"), sys.argv[1]))
