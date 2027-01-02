"""Unit tests for scripts/check_pr_size.py."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import check_pr_size as cps  # noqa: E402


def test_parse_numstat_z_handles_spaces_renames_and_binaries() -> None:
    raw = (
        b"10\t2\tbackend/app/my file.py\0"
        b"5\t1\t\0old/name.py\0new/name.py\0"
        b"-\t-\tdocs/diagram.png\0"
    )
    stats = cps.parse_numstat_z(raw)
    assert stats == [
        cps.FileStat(path="backend/app/my file.py", additions=10, deletions=2),
        cps.FileStat(path="new/name.py", additions=5, deletions=1),
        cps.FileStat(path="docs/diagram.png", additions=0, deletions=0, is_binary=True),
    ]
    assert cps.parse_numstat_z(b"") == []


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("backend/tests/test_matching.py", True),
        ("frontend/src/App.test.tsx", True),
        ("frontend/src/utils/foo.spec.ts", True),
        ("frontend/src/__tests__/helper.ts", True),
        ("backend/app/core/matching/engine.py", False),
        ("scripts/check_pr_size.py", False),
    ],
)
def test_is_test_file(path: str, expected: bool) -> None:
    assert cps.is_test_file(path) is expected


def test_summarize_diff_excludes_lockfiles_and_separates_tests() -> None:
    summary = cps.summarize_diff(
        [
            cps.FileStat(path="backend/app/pipeline.py", additions=220, deletions=10),
            cps.FileStat(path="backend/tests/test_pipeline.py", additions=180, deletions=0),
            cps.FileStat(path="frontend/package-lock.json", additions=5000, deletions=200),
            cps.FileStat(path="docs/arch.png", additions=0, deletions=0, is_binary=True),
        ]
    )
    assert summary.code_lines == 230
    assert summary.test_lines == 180
    assert summary.total_lines == 410
    assert summary.code_files == 1
    assert summary.test_files == 1
    assert summary.ignored_lockfiles == ("frontend/package-lock.json",)
    assert summary.binary_files == ("docs/arch.png",)


def test_evaluate_policy_enforces_code_and_total_caps_with_override_label() -> None:
    ok = cps.DiffSummary(450, 150, 600, (), (), 2, 1)
    assert cps.evaluate_policy(ok) == (True, [])

    too_much_code = cps.DiffSummary(451, 50, 501, (), (), 2, 1)
    passed, msgs = cps.evaluate_policy(too_much_code)
    assert passed is False
    assert "451" in msgs[0]

    too_much_total = cps.DiffSummary(300, 301, 601, (), (), 1, 2)
    passed, msgs = cps.evaluate_policy(too_much_total)
    assert passed is False
    assert "601" in msgs[0]

    passed, msgs = cps.evaluate_policy(too_much_total, labels=[cps.OVERRIDE_LABEL])
    assert passed is True
    assert cps.OVERRIDE_LABEL in msgs[0]


def test_parse_labels_env_rejects_non_list() -> None:
    assert cps._parse_labels_env(None) == []
    assert cps._parse_labels_env('["allow-large-pr"]') == ["allow-large-pr"]
    with pytest.raises(ValueError, match="JSON array"):
        cps._parse_labels_env('{"allow-large-pr": true}')
