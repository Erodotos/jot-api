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
from typing import Any

import pytest
import yaml

from jot_api.main import app

REPO_ROOT = Path(__file__).resolve().parents[2]
CONTRACT_REF = (REPO_ROOT / "CONTRACT_REF").read_text().strip()
CONTRACT_FILE = "docs/openapi.yaml"
# The contract's `servers` entry: its paths are served under this prefix.
API_PREFIX = "/api"
HTTP_METHODS = {"get", "put", "post", "delete", "options", "head", "patch", "trace"}

Operation = tuple[str, str]  # (METHOD, contract path), e.g. ("POST", "/auth/signup")

# Contract operations the app does not serve yet. Remove each one as its route lands.
PENDING: set[Operation] = {
    ("POST", "/auth/signup"),
    ("POST", "/auth/login"),
    ("POST", "/auth/logout"),
    ("GET", "/me"),
    ("GET", "/notes"),
    ("POST", "/notes"),
    ("GET", "/notes/{id}"),
    ("PUT", "/notes/{id}"),
}


def operations(spec: dict[str, Any], prefix: str = "") -> dict[Operation, set[str]]:
    """Map each operation in an OpenAPI document to its response status codes."""
    result: dict[Operation, set[str]] = {}
    for path, item in (spec.get("paths") or {}).items():
        if prefix:
            if not path.startswith(prefix + "/"):
                continue
            path = path.removeprefix(prefix)
        for method, operation in item.items():
            if method in HTTP_METHODS:
                result[(method.upper(), path)] = {str(code) for code in operation["responses"]}
    return result


def drift(
    contract: dict[Operation, set[str]],
    served: dict[Operation, set[str]],
    pending: set[Operation],
) -> list[str]:
    """Every difference between the contract and the app, as readable lines; empty if none."""
    problems: list[str] = []
    for op in sorted(pending - contract.keys()):
        problems.append(f"{op[0]} {op[1]} is PENDING but not in the contract")
    for op in sorted(pending & served.keys()):
        problems.append(f"{op[0]} {op[1]} is served now: remove it from PENDING")
    for op in sorted(contract.keys() - served.keys() - pending):
        problems.append(f"{op[0]} {op[1]} is in the contract but not served")
    for op in sorted(served.keys() - contract.keys()):
        problems.append(f"{op[0]} {op[1]} is served but not in the contract")
    for op in sorted(contract.keys() & served.keys()):
        if contract[op] != served[op]:
            problems.append(
                f"{op[0]} {op[1]} status codes: contract {sorted(contract[op])}, "
                f"app {sorted(served[op])}"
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
    shown = subprocess.run(  # noqa: S603 - fixed argv, no shell
        [git, "-C", str(directory), "show", f"{CONTRACT_REF}:{CONTRACT_FILE}"],
        capture_output=True,
        text=True,
        check=False,
    )
    if shown.returncode != 0:
        pytest.fail(
            f"cannot read {CONTRACT_FILE} at {CONTRACT_REF} in {directory} "
            f"(fetch the planning repo?): {shown.stderr.strip()}"
        )
    document: dict[str, Any] = yaml.safe_load(shown.stdout)
    return document


def test_contract_ref_is_pinned() -> None:
    assert CONTRACT_REF == "d716d287ec5843f65278b75d6e57c1a958c303ac"


def test_app_routes_match_the_pinned_contract() -> None:
    contract = operations(load_contract())
    served = operations(app.openapi(), prefix=API_PREFIX)
    assert drift(contract, served, PENDING) == []


# The checks below prove the drift test fails on each kind of difference.

CONTRACT = {("GET", "/me"): {"200", "401"}, ("POST", "/notes"): {"201", "401", "422"}}


def test_no_drift_when_routes_match_or_are_pending() -> None:
    served = {("GET", "/me"): {"200", "401"}}
    assert drift(CONTRACT, served, {("POST", "/notes")}) == []


def test_unbuilt_route_that_is_not_pending_is_drift() -> None:
    served = {("GET", "/me"): {"200", "401"}}
    assert drift(CONTRACT, served, set()) == ["POST /notes is in the contract but not served"]


def test_route_missing_from_the_contract_is_drift() -> None:
    served = {**CONTRACT, ("DELETE", "/notes"): {"204"}}
    assert drift(CONTRACT, served, set()) == ["DELETE /notes is served but not in the contract"]


def test_different_status_codes_are_drift() -> None:
    served = {**CONTRACT, ("GET", "/me"): {"200", "401", "422"}}
    assert drift(CONTRACT, served, set()) == [
        "GET /me status codes: contract ['200', '401'], app ['200', '401', '422']"
    ]


def test_pending_route_that_is_served_is_drift() -> None:
    assert drift(CONTRACT, CONTRACT, {("GET", "/me")}) == [
        "GET /me is served now: remove it from PENDING"
    ]


def test_pending_route_not_in_the_contract_is_drift() -> None:
    assert drift(CONTRACT, CONTRACT, {("GET", "/gone")}) == [
        "GET /gone is PENDING but not in the contract"
    ]


def test_operations_reads_methods_and_codes_and_strips_the_prefix() -> None:
    spec = {
        "paths": {
            "/api/notes/{id}": {
                "parameters": [{"name": "id"}],
                "get": {"responses": {"200": {}, 404: {}}},
            },
            "/openapi.json": {"get": {"responses": {"200": {}}}},
        }
    }
    assert operations(spec, prefix="/api") == {("GET", "/notes/{id}"): {"200", "404"}}
