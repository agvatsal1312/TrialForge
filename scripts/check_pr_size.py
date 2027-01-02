"""Enforce TrialForge PR size limits (non-test <= 450 lines, total non-lockfile <= 600 lines)."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

MAX_CODE_LINES = 450
MAX_TOTAL_LINES = 600
OVERRIDE_LABEL = "allow-large-pr"

LOCKFILE_NAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "pnpm-lock.yaml",
        "yarn.lock",
        "uv.lock",
        "poetry.lock",
    }
)


@dataclass(frozen=True)
class FileStat:
    """Line change counts for a single file from ``git diff --numstat -z``."""

    path: str
    additions: int
    deletions: int
    is_binary: bool = False

    @property
    def changed_lines(self) -> int:
        return self.additions + self.deletions


@dataclass(frozen=True)
class DiffSummary:
    """Aggregated PR diff metrics excluding lockfiles."""

    code_lines: int
    test_lines: int
    total_lines: int
    ignored_lockfiles: tuple[str, ...]
    binary_files: tuple[str, ...]
    code_files: int
    test_files: int


def is_lockfile(path: str) -> bool:
    return PurePosixPath(path).name in LOCKFILE_NAMES


def is_test_file(path: str) -> bool:
    norm = PurePosixPath(path)
    parts = norm.parts
    name = norm.name
    if "tests" in parts or "__tests__" in parts:
        return True
    if name.startswith("test_") and name.endswith(".py"):
        return True
    if name.endswith("_test.py"):
        return True
    return name.endswith((".test.ts", ".test.tsx", ".spec.ts", ".spec.tsx"))


def parse_numstat_z(raw: bytes) -> list[FileStat]:
    """Parse ``git diff --numstat --find-renames -z`` output safely (handles spaces/renames/binaries)."""
    if not raw:
        return []
    tokens = raw.split(b"\0")
    stats: list[FileStat] = []
    idx = 0
    while idx < len(tokens):
        entry = tokens[idx]
        idx += 1
        if not entry:
            continue
        fields = entry.decode("utf-8", errors="replace").split("\t", 2)
        if len(fields) != 3:
            continue
        add_s, del_s, path = fields
        if path == "":
            # Rename format with -z: "<add>\t<del>\t\0<old>\0<new>\0"
            if idx + 1 >= len(tokens):
                break
            idx += 1  # skip old path
            path = tokens[idx].decode("utf-8", errors="replace")
            idx += 1
        if add_s == "-" or del_s == "-":
            stats.append(FileStat(path=path, additions=0, deletions=0, is_binary=True))
        else:
            stats.append(FileStat(path=path, additions=int(add_s), deletions=int(del_s)))
    return stats


def summarize_diff(stats: Sequence[FileStat]) -> DiffSummary:
    code_lines = 0
    test_lines = 0
    code_files = 0
    test_files = 0
    ignored: list[str] = []
    binaries: list[str] = []

    for stat in stats:
        if is_lockfile(stat.path):
            ignored.append(stat.path)
            continue
        if stat.is_binary:
            binaries.append(stat.path)
            continue
        if is_test_file(stat.path):
            test_lines += stat.changed_lines
            test_files += 1
        else:
            code_lines += stat.changed_lines
            code_files += 1

    return DiffSummary(
        code_lines=code_lines,
        test_lines=test_lines,
        total_lines=code_lines + test_lines,
        ignored_lockfiles=tuple(sorted(ignored)),
        binary_files=tuple(sorted(binaries)),
        code_files=code_files,
        test_files=test_files,
    )


def evaluate_policy(
    summary: DiffSummary,
    labels: Sequence[str] = (),
    *,
    max_code_lines: int = MAX_CODE_LINES,
    max_total_lines: int = MAX_TOTAL_LINES,
) -> tuple[bool, list[str]]:
    """Return ``(passed, messages)`` against configured PR size caps."""
    violations: list[str] = []
    if summary.code_lines > max_code_lines:
        violations.append(
            f"Non-test diff is {summary.code_lines} lines (limit: {max_code_lines})."
        )
    if summary.total_lines > max_total_lines:
        violations.append(
            f"Total non-lockfile diff is {summary.total_lines} lines (limit: {max_total_lines})."
        )

    if not violations:
        return (True, [])
    if OVERRIDE_LABEL in set(labels):
        return (True, [f"Override label '{OVERRIDE_LABEL}' active: {' '.join(violations)}"])
    violations.append(
        "Split this PR into smaller focused slices (target 200-450 production lines per PR), "
        f"or ask a reviewer to apply '{OVERRIDE_LABEL}' for a rare unavoidable exception."
    )
    return (False, violations)


def _git_numstat(base_ref: str, head_ref: str) -> bytes:
    proc = subprocess.run(
        ["git", "-c", "core.quotepath=false", "diff", "--numstat", "--find-renames", "-z", f"{base_ref}...{head_ref}"],
        check=True,
        capture_output=True,
    )
    return proc.stdout


def _parse_labels_env(raw: str | None) -> list[str]:
    if not raw or not raw.strip():
        return []
    parsed = json.loads(raw)
    if not isinstance(parsed, list):
        raise ValueError("LABELS_JSON must be a JSON array of strings")
    return [str(item) for item in parsed]


def _format_summary(summary: DiffSummary, max_code_lines: int, max_total_lines: int) -> str:
    lines = [
        f"Non-test code: {summary.code_lines} lines across {summary.code_files} file(s) (limit: {max_code_lines})",
        f"Tests:         {summary.test_lines} lines across {summary.test_files} file(s)",
        f"Total counted: {summary.total_lines} lines (limit: {max_total_lines})",
    ]
    if summary.ignored_lockfiles:
        lines.append(f"Excluded lockfiles: {', '.join(summary.ignored_lockfiles)}")
    if summary.binary_files:
        lines.append(f"Binary files (0 text lines): {', '.join(summary.binary_files)}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check PR diff size against TrialForge limits.")
    parser.add_argument("--base", default=os.environ.get("BASE_SHA", "origin/main"))
    parser.add_argument("--head", default=os.environ.get("HEAD_SHA", "HEAD"))
    parser.add_argument("--max-code", type=int, default=MAX_CODE_LINES)
    parser.add_argument("--max-total", type=int, default=MAX_TOTAL_LINES)
    args = parser.parse_args(argv)

    if args.max_code < 1 or args.max_total < 1:
        print("Error: --max-code and --max-total must be >= 1", file=sys.stderr)
        return 2

    labels = _parse_labels_env(os.environ.get("LABELS_JSON"))
    summary = summarize_diff(parse_numstat_z(_git_numstat(args.base, args.head)))
    formatted = _format_summary(summary, args.max_code, args.max_total)
    print(formatted)

    passed, messages = evaluate_policy(
        summary,
        labels,
        max_code_lines=args.max_code,
        max_total_lines=args.max_total,
    )
    step_summary_path = os.environ.get("GITHUB_STEP_SUMMARY")
    if step_summary_path:
        status = "PASS" if passed else "FAIL"
        with open(step_summary_path, "a", encoding="utf-8") as fh:
            fh.write(f"### PR size check: {status}\n\n```\n{formatted}\n```\n")
            if messages:
                fh.write("\n" + "\n".join(f"- {m}" for m in messages) + "\n")

    if not passed:
        for msg in messages:
            print(f"::error::{msg}")
        return 1
    for msg in messages:
        print(f"::warning::{msg}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
