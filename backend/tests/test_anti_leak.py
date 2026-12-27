"""Tests for anti-leak security guards and allow-list data preparation."""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

from app.core.security import SecurityError, assert_safe_path, assert_safe_zip_member  # noqa: E402
import prepare_data as pd_mod  # noqa: E402


@pytest.mark.parametrize(
    "bad_path",
    [
        "Protocols/NEST 3.0 Digital Protocols - Library Traceability (Organiser Only).xlsx",
        "data/organiser only.xlsx",
        "data/Organizer Only copy.xlsx",
        "../secret.json",
        "protocols/../../etc/passwd",
    ],
)
def test_assert_safe_path_blocks_forbidden_and_traversal(bad_path: str) -> None:
    with pytest.raises(SecurityError):
        assert_safe_path(bad_path)


def test_assert_safe_path_blocks_escape_outside_base_dir(tmp_path: Path) -> None:
    base = tmp_path / "allowed"
    base.mkdir()
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    with pytest.raises(SecurityError):
        assert_safe_path(outside, base_dir=base)


def test_assert_safe_zip_member_blocks_absolute_and_denied() -> None:
    with pytest.raises(SecurityError):
        assert_safe_zip_member("/etc/passwd")
    with pytest.raises(SecurityError):
        assert_safe_zip_member("C:\\Windows\\system32\\config")
    with pytest.raises(SecurityError):
        assert_safe_zip_member("Library Traceability (Organiser Only).xlsx")


def test_allow_list_contains_no_denied_entries() -> None:
    assert len(pd_mod.ALLOWED_FILES) == 30
    for member, (dest, sha) in pd_mod.ALLOWED_FILES.items():
        assert_safe_zip_member(member)
        assert_safe_zip_member(dest)
        assert len(sha) == 64


def test_prepare_data_extracts_only_allow_listed_files(tmp_path: Path) -> None:
    out_dir = tmp_path / "ps03"
    manifest = pd_mod.prepare_data(pd_mod.DEFAULT_ZIP_PATH, out_dir)

    assert manifest["extracted_count"] == 30
    assert manifest["skipped_count"] == 1

    all_files = list(out_dir.rglob("*"))
    for p in all_files:
        low = p.name.lower()
        assert "organiser" not in low
        assert "traceability" not in low

    loaded = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert loaded["extracted_count"] == 30


def test_prepare_data_fails_on_sha256_mismatch(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_zip = tmp_path / "fake.zip"
    member = "Library/Library/Library_Report_List.json"
    with zipfile.ZipFile(fake_zip, "w") as zf:
        zf.writestr(member, b'{"tampered": true}')

    monkeypatch.setattr(
        pd_mod,
        "ALLOWED_FILES",
        {member: ("library/Library_Report_List.json", "0" * 64)},
    )
    with pytest.raises(SecurityError, match="SHA-256 mismatch"):
        pd_mod.prepare_data(fake_zip, tmp_path / "out")
