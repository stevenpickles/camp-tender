"""The release workflow's tag rules and release notes, which only a pushed tag exercises."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

REPO = Path(__file__).resolve().parents[2]

CHANGELOG = """# Changelog

## [Unreleased]

### Added

- Not released yet.

## [0.2.0] - 2027-01-10

### Added

- The 0.2.0 change.

## [0.1.0] - 2026-12-22

### Added

- The first release.
"""


def _load(name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, REPO / "scripts" / f"{name}.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def tag() -> ModuleType:
    return _load("release_tag")


@pytest.fixture(scope="module")
def notes() -> ModuleType:
    return _load("release_notes")


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("v0.1.0", ("final", "main")),
        ("v1.12.3", ("final", "main")),
        ("v0.2.0rc1", ("rc", "release/v0.2.0")),
        ("v0.2.0rc12", ("rc", "release/v0.2.0")),
    ],
)
def test_a_release_belongs_on_main_and_a_candidate_on_its_release_branch(
    tag: ModuleType, name: str, expected: tuple[str, str]
) -> None:
    assert tag.classify(name) == expected


@pytest.mark.parametrize(
    "name",
    [
        "v0.2.0.dev0",  # development builds are never released
        "v0.2.0-rc.1",  # SemVer spelling: uv would report 0.2.0rc1, so it could never match
        "v0.2.0rc0",
        "v0.2.0a1",
        "v0.2.0b1",
        "v0.2",
        "v01.2.0",
        "0.2.0",
        "v0.2.0rc1-fix",
        "v0.2.0\n",
        "v0.1.1\u0663",  # an Arabic-Indic digit
        "v0.2.0rc1\u0663",
    ],
)
def test_any_other_tag_is_refused(tag: ModuleType, name: str) -> None:
    with pytest.raises(SystemExit, match="not released"):
        tag.classify(name)


def test_a_release_gets_only_its_own_entry(notes: ModuleType) -> None:
    assert notes.entry(CHANGELOG, "0.2.0") == "### Added\n\n- The 0.2.0 change."
    assert notes.entry(CHANGELOG, "0.1.0") == "### Added\n\n- The first release."


def test_a_candidate_gets_the_entry_of_the_release_it_leads_to(notes: ModuleType) -> None:
    assert notes.entry(CHANGELOG, "0.2.0rc3") == notes.entry(CHANGELOG, "0.2.0")


def test_a_version_with_no_closed_entry_has_no_notes(notes: ModuleType) -> None:
    for version in ("0.3.0", "0.3.0rc1", "0.2.0.dev0"):
        with pytest.raises(SystemExit, match="no entry"):
            notes.entry(CHANGELOG, version)
