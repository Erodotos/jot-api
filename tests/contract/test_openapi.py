"""Contract drift test: the app's routes must match docs/openapi.yaml at the pinned CONTRACT_REF.

The contract is read from the planning repo (`Erodotos/jot-planning`), cloned beside this repo
as `../jot-planning` (override with JOT_PLANNING_DIR). It is read with `git show CONTRACT_REF:...`,
so a local clone on another commit still checks against the pinned contract. CI checks the
planning repo out at CONTRACT_REF; there, a missing clone fails the test instead of skipping it.

Compared per operation (method + path): that it exists on both sides, and its set of response
status codes. Routes not built yet are listed in PENDING, which must only shrink: a pending
route that the app now serves, or that the contract no longer has, also fails the test.
"""

import os
import shutil
import subprocess
from pathlib import Path
from typing import Any, NamedTuple

import pytest
import yaml

from jot_api.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_REF = (REPO_ROOT / "CONTRACT_REF").read_text().strip()
CONTRACT_FILE = "docs/openapi.yaml"
# The contract's `servers` entry: its paths are served under this prefix.
API_PREFIX = "/api"
HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}


class Operation(NamedTuple):
    method: str  # upper case
    path: str  # as the contract writes it, without API_PREFIX

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


# Contract operations the app does not serve yet. Remove each one as its route lands.
PENDING: set[Operation] = {
    Operation("POST", "/auth/signup"),
    Operation("POST", "/auth/login"),
    Operation("POST", "/auth/logout"),
    Operation("GET", "/me"),
    Operation("GET", "/notes"),
    Operation("POST", "/notes"),
    Operation("GET", "/notes/{id}"),
    Operation("PUT", "/notes/{id}"),
}


def operations(spec: dict[str, Any], prefix: str = "") -> dict[Operation, set[str]]:
    """Map each operation in an OpenAPI document to its response status codes.

    With a prefix, it is stripped from paths under it; any other path is marked as outside the
    prefix, so it can never match a contract path and shows up as drift.
    """
    result: dict[Operation, set[str]] = {}
    for path, item in (spec.get("paths") or {}).items():
        if prefix:
            if path.startswith(prefix + "/"):
                path = path.removeprefix(prefix)
            else:
                path = f"{path} (outside {prefix})"
        for method, operation in item.items():
            if method in HTTP_METHODS:
                codes = {str(code) for code in operation["responses"]}
                result[Operation(method.upper(), path)] = codes
    return result


def drift(
    contract: dict[Operation, set[str]],
    served: dict[Operation, set[str]],
    pending: set[Operation],
) -> list[str]:
    """Every difference between the contract and the app, as readable lines; empty if none."""
    problems: list[str] = []
    for op in sorted(pending - contract.keys()):
        problems.append(f"{op} is PENDING but not in the contract")
    for op in sorted(pending & served.keys()):
        problems.append(f"{op} is served now: remove it from PENDING")
    for op in sorted(contract.keys() - served.keys() - pending):
        problems.append(f"{op} is in the contract but not served")
    for op in sorted(served.keys() - contract.keys()):
        problems.append(f"{op} is served but not in the contract")
    for op in sorted(contract.keys() & served.keys()):
        if contract[op] != served[op]:
            problems.append(
                f"{op} status codes: contract {sorted(contract[op])}, app {sorted(served[op])}"
            )
    return problems


def planning_dir() -> Path:
    return Path(os.environ.get("JOT_PLANNING_DIR", REPO_ROOT.parent / "jot-planning"))


def load_contract() -> dict[str, Any]:
    directory = planning_dir()
    if not (directory / ".git").exists():
        message = f"planning repo not found at {directory} (set JOT_PLANNING_DIR)"
        if os.environ.get("CI"):
            pytest.fail(message)
        pytest.skip(message)
    git = shutil.which("git")
    assert git, "git is needed to read the pinned contract"
    git_show = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [git, "-C", str(directory), "show", f"{CONTRACT_REF}:{CONTRACT_FILE}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if git_show.returncode != 0:
        pytest.fail(
            f"cannot read {CONTRACT_FILE} at {CONTRACT_REF} in {directory} "
            f"(fetch the planning repo?): {git_show.stderr.strip()}"
        )
    document: dict[str, Any] = yaml.safe_load(git_show.stdout)
    return document


def test_app_routes_match_the_pinned_contract() -> None:
    contract = operations(load_contract())
    served = operations(app.openapi(), prefix=API_PREFIX)
    assert drift(contract, served, PENDING) == []


# The checks below prove the drift test fails on each kind of difference.

ME = Operation("GET", "/me")
CREATE_NOTE = Operation("POST", "/notes")
SAMPLE_CONTRACT = {ME: {"200", "401"}, CREATE_NOTE: {"201", "401", "422"}}


def test_no_drift_when_routes_match_or_are_pending() -> None:
    served = {ME: {"200", "401"}}
    assert drift(SAMPLE_CONTRACT, served, {CREATE_NOTE}) == []


def test_unbuilt_route_that_is_not_pending_is_drift() -> None:
    served = {ME: {"200", "401"}}
    assert drift(SAMPLE_CONTRACT, served, set()) == [
        "POST /notes is in the contract but not served"
    ]


def test_route_missing_from_the_contract_is_drift() -> None:
    served = {**SAMPLE_CONTRACT, Operation("DELETE", "/notes"): {"204"}}
    assert drift(SAMPLE_CONTRACT, served, set()) == [
        "DELETE /notes is served but not in the contract"
    ]


def test_different_status_codes_are_drift() -> None:
    served = {**SAMPLE_CONTRACT, ME: {"200", "401", "422"}}
    assert drift(SAMPLE_CONTRACT, served, set()) == [
        "GET /me status codes: contract ['200', '401'], app ['200', '401', '422']"
    ]


def test_pending_route_that_is_served_is_drift() -> None:
    assert drift(SAMPLE_CONTRACT, SAMPLE_CONTRACT, {ME}) == [
        "GET /me is served now: remove it from PENDING"
    ]


def test_pending_route_not_in_the_contract_is_drift() -> None:
    assert drift(SAMPLE_CONTRACT, SAMPLE_CONTRACT, {Operation("GET", "/gone")}) == [
        "GET /gone is PENDING but not in the contract"
    ]


def test_operations_reads_methods_and_codes_and_strips_the_prefix() -> None:
    spec = {
        "paths": {
            "/api/notes/{id}": {
                "parameters": [{"name": "id"}],
                "get": {"responses": {"200": {}, 404: {}}},
            },
        }
    }
    assert operations(spec, prefix="/api") == {Operation("GET", "/notes/{id}"): {"200", "404"}}


def test_route_outside_the_prefix_is_drift() -> None:
    spec: dict[str, Any] = {"paths": {"/me": {"get": {"responses": {"200": {}, "401": {}}}}}}
    served = operations(spec, prefix="/api")
    assert drift({ME: {"200", "401"}}, served, set()) == [
        "GET /me is in the contract but not served",
        "GET /me (outside /api) is served but not in the contract",
    ]
