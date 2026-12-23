"""Say what a release tag is, and which branch it must be on; refuse any other tag.

``vX.Y.Z`` is a release: it must be a first-parent commit of ``main``.
``vX.Y.ZrcN`` is a release candidate, a fixed build for a hardware session: it must be a
first-parent commit of ``release/vX.Y.Z``. Development versions (``.dev0``) are never tagged.

Prints ``<kind> <branch>``, such as ``final main`` or ``rc release/v0.2.0``.
"""

import re
import sys

TAG = re.compile(
    r"v(?P<base>(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*))(?:rc(?P<rc>[1-9]\d*))?",
    re.ASCII,  # \d would match any Unicode digit
)


def classify(tag: str) -> tuple[str, str]:
    match = TAG.fullmatch(tag)
    if not match:
        raise SystemExit(f"{tag} is not vX.Y.Z or vX.Y.ZrcN, so it is not released")
    if match["rc"] is None:
        return "final", "main"
    return "rc", f"release/v{match['base']}"


if __name__ == "__main__":
    if len(sys.argv) != 2:
        raise SystemExit("usage: release_tag.py vX.Y.Z[rcN]")
    print(*classify(sys.argv[1]))
