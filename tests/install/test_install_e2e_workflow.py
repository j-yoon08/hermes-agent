"""Regression tests for .github/workflows/install-e2e.yml trigger contract.

These only check the workflow's path-filter *contract* as declared in YAML;
they do not emulate GitHub's actual event-to-workflow matching.
"""

from __future__ import annotations

import fnmatch
from pathlib import Path, PurePath

import yaml

WORKFLOW_PATH = Path(__file__).parents[2] / ".github" / "workflows" / "install-e2e.yml"

INCLUDED_PATHS = [
    "scripts/install.sh",
    "scripts/sandbox/pick-release-tags.sh",
    "hermes_cli/update.py",
    "uv.lock",
    ".github/workflows/install-e2e.yml",
    "tests/install/test_install_e2e_workflow.py",
]

EXCLUDED_PATHS = [
    "README.md",
    "docs/guide.md",
    "gateway/platforms/slack.py",
    "tools/weather.py",
]


def _load_workflow() -> dict:
    with WORKFLOW_PATH.open() as f:
        return yaml.load(f, Loader=yaml.BaseLoader)


def _push_config(workflow: dict) -> dict:
    # BaseLoader keeps 'on' as a string key, but YAML 1.1 would otherwise
    # coerce it to bool True; BaseLoader avoids that entirely.
    return workflow["on"]["push"]


def _path_matches(path_patterns: list[str], candidate: str) -> bool:
    candidate_path = PurePath(candidate)
    for pattern in path_patterns:
        if fnmatch.fnmatch(candidate, pattern):
            return True
        if pattern.endswith("/**") and candidate_path.match(pattern):
            return True
        if pattern.endswith("/**") and candidate.startswith(pattern[:-3] + "/"):
            return True
    return False


def test_no_schedule_and_no_pull_request_trigger():
    workflow = _load_workflow()
    on = workflow["on"]
    assert "schedule" not in on
    assert "pull_request" not in on


def test_manual_inputs_preserved():
    workflow = _load_workflow()
    inputs = workflow["on"]["workflow_dispatch"]["inputs"]
    assert inputs["route"]["default"] == "both"
    assert inputs["route"]["options"] == ["both", "update", "installer"]
    assert inputs["tag-count"]["default"] == "5"


def test_push_only_targets_main_branch():
    push = _push_config(_load_workflow())
    assert push["branches"] == ["main"]


def test_existing_tag_patterns_preserved():
    push = _push_config(_load_workflow())
    assert push["tags"] == [
        "v[0-9]+.[0-9]+.[0-9]+",
        "v[0-9]+.[0-9]+.[0-9]+.[0-9]+",
    ]


def test_jobs_representative_keys_unchanged():
    workflow = _load_workflow()
    jobs = workflow["jobs"]
    assert set(jobs.keys()) == {"pick-releases", "update", "installer"}
    assert jobs["update"]["uses"] == "./.github/workflows/install-e2e-run.yml"
    assert jobs["installer"]["strategy"]["max-parallel"] == "3"
    assert workflow["permissions"]["contents"] == "read"
    assert workflow["concurrency"]["cancel-in-progress"] == "true"


def test_included_paths_match_filter():
    push = _push_config(_load_workflow())
    patterns = push["paths"]
    for path in INCLUDED_PATHS:
        assert _path_matches(patterns, path), f"expected {path} to match paths filter"


def test_excluded_paths_do_not_match_filter():
    push = _push_config(_load_workflow())
    patterns = push["paths"]
    for path in EXCLUDED_PATHS:
        assert not _path_matches(patterns, path), f"expected {path} to be excluded"
