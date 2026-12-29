"""The web UI's logic, run by Node, and static rules over its files."""

from __future__ import annotations

import json
import re
import subprocess
from pathlib import Path

import pytest
from camp_tender.drivers.home_assistant import HA_FIELDS
from camp_tender.drivers.victron_gx import GX_FIELDS
from camp_tender.models import Source
from camp_tender.web_ui import FOLDER, WEB_FILES

from tests.helpers.static_rules import web_problems

REPO = Path(__file__).resolve().parents[2]
SUITES = sorted((REPO / "tests" / "web").glob("*.test.mjs"))
FILES = {path.name: path.read_text(encoding="utf-8") for path in FOLDER.iterdir()}


@pytest.mark.parametrize("suite", SUITES, ids=lambda path: path.name.split(".")[0])
def test_web_logic(node: str, suite: Path) -> None:
    done = subprocess.run(  # noqa: S603
        [node, "--test", "--test-timeout=10000", "--test-reporter=tap", str(suite)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    # A run that finds no tests also ends well.
    passed = re.search(r"^# pass (\d+)$", done.stdout, re.MULTILINE)
    assert passed is not None, done.stdout
    assert int(passed[1]) == len(re.findall(r"^test\(", suite.read_text("utf-8"), re.MULTILINE)) > 0


def test_there_are_web_suites() -> None:
    names = {path.name.split(".")[0] for path in SUITES}
    assert names >= {"commands", "exceptions", "link", "pairing", "protocol", "readings"}


def test_web_files_stay_local_and_make_no_markup() -> None:
    assert [problem for name, text in FILES.items() for problem in web_problems(name, text)] == []


@pytest.mark.parametrize(
    ("name", "bad"),
    [
        ("a.mjs", "fetch('https://example.com/x')"),
        ("a.html", '<link href="//cdn.example.com/x.css">'),
        ("a.css", "@import 'other.css';"),
        ("a.css", "background:url(//example.com/x.png)"),
        ("a.mjs", "node.innerHTML = record.value;"),
        ("a.mjs", "node.insertAdjacentHTML('beforeend', text);"),
        ("a.mjs", "eval(text)"),
        ("a.html", "<script>go()</script>"),
        ("a.html", '<p style="color:red">'),
        ("a.html", '<button onclick="go()">'),
    ],
)
def test_a_bad_web_file_is_detected(name: str, bad: str) -> None:
    assert web_problems(name, bad)


def test_every_web_file_is_served_and_every_reference_leads_to_one() -> None:
    assert sorted(FILES) == sorted(name for name, _ in WEB_FILES.values())
    for name, text in FILES.items():
        targets = re.findall(r"""(?:from\s+'\.|(?:src|href)="(?=/))(/[^'"]*)""", text)
        assert set(targets) <= set(WEB_FILES), name
        if name == "index.html":
            assert len(targets) == 3


def test_only_one_module_can_ask_for_a_command() -> None:
    assert [name for name, text in FILES.items() if "command-tickets" in text] == ["commands.mjs"]


def test_the_catalog_names_every_reading_and_source(node: str) -> None:
    script = (
        f"import {{ FIELDS, SOURCES }} from {json.dumps((FOLDER / 'catalog.mjs').as_uri())};"
        "console.log(JSON.stringify([[...FIELDS.values()], [...SOURCES.keys()]]))"
    )
    done = subprocess.run(  # noqa: S603
        [node, "--input-type=module", "--eval", script],
        capture_output=True, text=True, encoding="utf-8", timeout=60, check=True,
    )  # fmt: skip
    fields, sources = json.loads(done.stdout)
    kinds = {f.logical_device_id: f.kind.value for f in HA_FIELDS}
    kinds |= {f.logical_device_id: "number" for f in GX_FIELDS}
    assert {field["id"]: field["kind"] for field in fields} == kinds
    labels = [field["label"] for field in fields]
    assert len(labels) == len(set(labels)), "a light and an awning must not read the same"
    assert set(sources) == set(Source)
