# SPDX-License-Identifier: AGPL-3.0-or-later
"""The coverage gates stay at 100% with nothing excluded (Issue #821).

Backend and frontend coverage are held at 100% on every metric with zero
tolerance. These tests pin the four places that could quietly loosen that:
the gate numbers themselves (pyproject, lint.yml, vite.config.ts), what each
tool is told to leave out of the denominator, and ignore comments in source.
"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path

SMART_VENT = Path(__file__).resolve().parents[2]
REPO = SMART_VENT.parent
BACKEND = SMART_VENT / "backend"
FRONTEND_SRC = SMART_VENT / "frontend" / "src"
VITE_CONFIG = SMART_VENT / "frontend" / "vite.config.ts"
LINT_YML = REPO / ".github" / "workflows" / "lint.yml"

# Comments that tell coverage.py or V8/Istanbul to skip code.
IGNORE_COMMENT = re.compile(
    r"pragma:\s*no\s*(cover|branch)|(istanbul|c8|v8)\s+ignore",
    re.IGNORECASE,
)

# The one exclusion in source: a type-only import that would be a circular
# import if it ran (fan_controller imports cycle_engine's types, cycle_engine
# imports fan_controller). It is never executed, by design.
ALLOWED = {
    (
        "engine/fan_controller.py",
        "if TYPE_CHECKING:  # pragma: no cover - import for type hints only",
    ),
}


def _pyproject() -> dict:
    with (SMART_VENT / "pyproject.toml").open("rb") as fh:
        return tomllib.load(fh)


def _backend_sources() -> list[Path]:
    # Mirrors pyproject's `omit = ["backend/tests/*"]`: only the top-level
    # tests/ directory is left out.
    return sorted(p for p in BACKEND.rglob("*.py") if p.relative_to(BACKEND).parts[0] != "tests")


def _frontend_sources() -> list[Path]:
    return sorted(
        p
        for p in FRONTEND_SRC.rglob("*")
        if p.suffix in (".ts", ".tsx")
        and not re.search(r"\.test\.tsx?$", p.name)
        # Mirrors vite.config.ts's `src/test/**` exclude: top-level only.
        and p.relative_to(FRONTEND_SRC).parts[0] != "test"
    )


def _ignore_comments(root: Path, files: list[Path]) -> set[tuple[str, str]]:
    return {
        (str(path.relative_to(root)), line.strip())
        for path in files
        for line in path.read_text(encoding="utf-8").splitlines()
        if IGNORE_COMMENT.search(line)
    }


def test_the_scanners_see_the_source_trees() -> None:
    # Guards the guards: an empty file list would make every check below pass.
    assert BACKEND / "engine" / "cycle_engine.py" in _backend_sources()
    assert FRONTEND_SRC / "App.tsx" in _frontend_sources()
    assert FRONTEND_SRC / "main.tsx" in _frontend_sources()
    assert not any(p.relative_to(BACKEND).parts[0] == "tests" for p in _backend_sources())
    assert not any(p.name.endswith((".test.ts", ".test.tsx")) for p in _frontend_sources())


def test_the_ignore_pattern_matches_every_spelling() -> None:
    for comment in (
        "# pragma: no cover",
        "# pragma: no branch",
        "#pragma:no cover",
        "/* istanbul ignore next */",
        "/* c8 ignore start */",
        "/* v8 ignore next 3 */",
        "// v8 ignore else",
    ):
        assert IGNORE_COMMENT.search(comment), comment
    assert not IGNORE_COMMENT.search("# no branch of its own for that")


def test_no_backend_source_carries_a_coverage_ignore_comment() -> None:
    assert _ignore_comments(BACKEND, _backend_sources()) == ALLOWED


def test_no_frontend_source_carries_a_coverage_ignore_comment() -> None:
    assert _ignore_comments(FRONTEND_SRC, _frontend_sources()) == set()


def test_backend_gate_is_100_with_branches_and_only_tests_omitted() -> None:
    cov = _pyproject()["tool"]["coverage"]
    assert cov["report"]["fail_under"] == 100
    assert cov["run"]["branch"] is True
    assert cov["run"]["source"] == ["backend"]
    assert cov["run"]["omit"] == ["backend/tests/*"]
    for key in ("exclude_lines", "exclude_also", "partial_branches", "partial_also"):
        assert key not in cov["report"], key


def test_backend_per_metric_floors_are_100() -> None:
    text = LINT_YML.read_text(encoding="utf-8")
    assert re.findall(r"^\s*STATEMENT_FLOOR = (\S+)$", text, re.MULTILINE) == ["100.0"]
    assert re.findall(r"^\s*BRANCH_FLOOR = (\S+)$", text, re.MULTILINE) == ["100.0"]


def test_test_count_tripwires_were_raised_with_the_suites() -> None:
    # The mass-deletion tripwires in lint.yml keep headroom below the current
    # counts (consolidating tests must stay possible) but may only go up.
    # Raised with Issue #821 to sit about 5% below the suites at the time:
    # backend 3,325 tests, frontend 1,278.
    text = LINT_YML.read_text(encoding="utf-8")
    backend, frontend = (int(n) for n in re.findall(r"^\s*MIN=(\d+)$", text, re.MULTILINE))
    assert backend >= 3150
    assert frontend >= 1200


def test_frontend_thresholds_are_100_on_every_metric() -> None:
    text = VITE_CONFIG.read_text(encoding="utf-8")
    block = re.search(r"thresholds:\s*\{([^}]*)\}", text)
    assert block, "vite.config.ts has no coverage thresholds"
    found = dict(re.findall(r"(\w+):\s*([\d.]+)", block.group(1)))
    assert found == {"lines": "100", "functions": "100", "branches": "100", "statements": "100"}


def test_frontend_measures_every_source_file_and_leaves_out_only_tests() -> None:
    text = VITE_CONFIG.read_text(encoding="utf-8")
    assert 'include: ["src/**/*.{ts,tsx}"],' in text
    excludes = re.findall(r"^\s*exclude:\s*(\[.*\]),?$", text, re.MULTILINE)
    assert excludes == ['["src/**/*.test.{ts,tsx}", "src/test/**", "src/vite-env.d.ts"]']
