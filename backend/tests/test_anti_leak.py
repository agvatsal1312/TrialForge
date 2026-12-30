"""Tests for anti-leak security guards, ignore rules, and allow-list data preparation."""

from __future__ import annotations

import hashlib
import json
import re
import stat
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))
sys.path.insert(0, str(REPO_ROOT / "scripts"))

import prepare_data as pd_mod  # noqa: E402
from app.core.security import SecurityError, assert_safe_path, assert_safe_zip_member  # noqa: E402


@pytest.mark.parametrize(
    "bad_path",
    [
        "Protocols/NEST 3.0 Digital Protocols - Library Traceability (Organiser Only).xlsx",
        "data/organiser only.xlsx",
        "data/Organizer Only copy.xlsx",
        "data/Organiser_Only.xlsx",
        "data/organiser-only.xlsx",
        "data/ORGANISER_ONLY.xlsx",
        "data/Organiser  Only.xlsx",
        "data/Organiser\u00a0Only.xlsx",
        "data/OrganiserOnly.xlsx",
        "data/organiser/only.xlsx",
        "data/Organiser\u200bOnly.xlsx",
        "data/\uff2frganiser Only.xlsx",
        "data/Library_Traceability.xlsx",
        "data/LIBRARY_TRACEABILITY.xlsx",
        "protocols/a.json\x00.txt",
        "../secret.json",
        "protocols/../../etc/passwd",
        "protocols\\..\\secret.json",
        "C:../secret.json",
        "C:relative.txt",
        "/etc/passwd",
        "\\etc\\passwd",
        "\\\\server\\share\\file.xlsx",
    ],
)
def test_assert_safe_path_blocks_bypass_and_traversal_variants(bad_path: str) -> None:
    with pytest.raises(SecurityError):
        assert_safe_path(bad_path)


def test_assert_safe_path_accepts_valid_relative_paths() -> None:
    assert_safe_path("protocols/BRCA-304_USDM_v4_Protocol_V1.0.json")
    assert_safe_path("library/v1..v2.json")


def test_assert_safe_path_custom_uppercase_denied_token() -> None:
    with pytest.raises(SecurityError):
        assert_safe_path("data/Secret.xlsx", denied_substrings=("Secret",))


def test_assert_safe_path_null_byte_with_base_dir_raises_security_error(tmp_path: Path) -> None:
    with pytest.raises(SecurityError):
        assert_safe_path("protocols/a.json\x00.txt", base_dir=tmp_path)


def test_assert_safe_path_blocks_escape_and_allows_parent_dir_phrase(tmp_path: Path) -> None:
    base = tmp_path / "organiser only workspace"
    base.mkdir()
    good = base / "protocols" / "BRCA-304.json"
    good.parent.mkdir()
    good.write_text("{}", encoding="utf-8")
    assert_safe_path(good, base_dir=base)

    sibling = tmp_path / "organiser only workspace_evil"
    sibling.mkdir()
    evil = sibling / "file.json"
    evil.write_text("{}", encoding="utf-8")
    with pytest.raises(SecurityError):
        assert_safe_path(evil, base_dir=base)

    with pytest.raises(SecurityError):
        assert_safe_path(base / ".." / "secret.json", base_dir=base)


def test_assert_safe_zip_member_blocks_absolute_and_denied() -> None:
    with pytest.raises(SecurityError):
        assert_safe_zip_member("/etc/passwd")
    with pytest.raises(SecurityError):
        assert_safe_zip_member("C:\\Windows\\system32\\config")
    with pytest.raises(SecurityError):
        assert_safe_zip_member("data/Organiser_Only.xlsx")
    with pytest.raises(SecurityError):
        assert_safe_zip_member("data/OrganiserOnly.xlsx")


def test_allow_list_invariants() -> None:
    assert len(pd_mod.ALLOWED_FILES) == 30
    seen: set[str] = set()
    for member, (dest, sha) in pd_mod.ALLOWED_FILES.items():
        assert_safe_zip_member(member)
        assert_safe_zip_member(dest)
        assert re.fullmatch(r"[0-9a-f]{64}", sha)
        assert dest.lower() not in seen
        seen.add(dest.lower())


def test_prepare_data_extracts_only_allow_listed_files(tmp_path: Path) -> None:
    out_dir = tmp_path / "ps03"
    manifest = pd_mod.prepare_data(pd_mod.DEFAULT_ZIP_PATH, out_dir)

    assert manifest["extracted_count"] == 30
    assert manifest["skipped_count"] == 1

    for p in out_dir.rglob("*"):
        low = p.name.lower()
        assert "organiser" not in low
        assert "organizer" not in low
        assert "traceability" not in low

    manifest_path = out_dir / "manifest.json"
    assert stat.S_IMODE(out_dir.stat().st_mode) == 0o755
    for d in out_dir.rglob("*"):
        if d.is_dir():
            assert stat.S_IMODE(d.stat().st_mode) == 0o755
    assert stat.S_IMODE(manifest_path.stat().st_mode) == 0o644
    raw_manifest = manifest_path.read_text(encoding="utf-8")
    assert "organiser" not in raw_manifest.lower()
    assert "organizer" not in raw_manifest.lower()
    loaded = json.loads(raw_manifest)
    assert loaded["extracted_count"] == 30
    for entry in loaded["files"]:
        file_path = out_dir / entry["output_path"]
        assert stat.S_IMODE(file_path.stat().st_mode) == 0o644
        file_bytes = file_path.read_bytes()
        assert len(file_bytes) == entry["size_bytes"]
        assert hashlib.sha256(file_bytes).hexdigest() == entry["sha256"]


def test_prepare_data_rejects_duplicate_and_symlink_entries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    member = "Library/Library/Library_Report_List.json"
    payload = b'{"ok": true}'
    sha = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(pd_mod, "ALLOWED_FILES", {member: ("library/Library_Report_List.json", sha)})

    dup_zip = tmp_path / "dup.zip"
    with zipfile.ZipFile(dup_zip, "w") as zf:
        zf.writestr(member, b'{"evil": true}')
        zf.writestr(member, payload)
    with pytest.raises(SecurityError, match="Duplicate archive member"):
        pd_mod.prepare_data(dup_zip, tmp_path / "out_dup")

    sym_zip = tmp_path / "sym.zip"
    with zipfile.ZipFile(sym_zip, "w") as zf:
        zi = zipfile.ZipInfo(member)
        zi.external_attr = (stat.S_IFLNK | 0o777) << 16
        zf.writestr(zi, b"../outside")
    with pytest.raises(SecurityError, match="symlink"):
        pd_mod.prepare_data(sym_zip, tmp_path / "out_sym")


def test_prepare_data_enforces_size_cap_and_no_temp_leftovers(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = "Library/Library/Library_Report_List.json"
    payload = b"x" * 2048
    sha = hashlib.sha256(payload).hexdigest()
    monkeypatch.setattr(pd_mod, "ALLOWED_FILES", {member: ("library/Library_Report_List.json", sha)})

    big_zip = tmp_path / "big.zip"
    with zipfile.ZipFile(big_zip, "w") as zf:
        zf.writestr(member, payload)

    out_dir = tmp_path / "out_big"
    with pytest.raises(SecurityError, match="size limit"):
        pd_mod.prepare_data(big_zip, out_dir, max_member_bytes=1024)
    assert list(out_dir.rglob(".tf_tmp_*")) == []


def test_prepare_data_fails_on_sha256_mismatch_and_preexisting_forbidden(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = "Library/Library/Library_Report_List.json"
    payload = b'{"tampered": true}'
    fake_zip = tmp_path / "fake.zip"
    with zipfile.ZipFile(fake_zip, "w") as zf:
        zf.writestr(member, payload)

    monkeypatch.setattr(pd_mod, "ALLOWED_FILES", {member: ("library/Library_Report_List.json", "0" * 64)})
    out_dir = tmp_path / "out"
    with pytest.raises(SecurityError, match="SHA-256 mismatch"):
        pd_mod.prepare_data(fake_zip, out_dir)
    assert not (out_dir / "library" / "Library_Report_List.json").exists()

    dirty = tmp_path / "dirty"
    dirty.mkdir()
    (dirty / "organiser_only.xlsx").write_bytes(b"stale")
    with pytest.raises(SecurityError):
        pd_mod.prepare_data(fake_zip, dirty)


def test_ignore_files_cover_nested_and_case_variants() -> None:
    dockerignore = (REPO_ROOT / ".dockerignore").read_text(encoding="utf-8")
    assert "**/*[Oo][Rr][Gg][Aa][Nn][Ii][SsZz][Ee][Rr]*[Oo][Nn][Ll][Yy]*" in dockerignore
    assert "**/*[Ll][Ii][Bb][Rr][Aa][Rr][Yy]*[Tt][Rr][Aa][Cc][Ee][Aa][Bb][Ii][Ll][Ii][Tt][Yy]*" in dockerignore
    assert "**/*.db" in dockerignore
    assert "**/.env" in dockerignore
    dockerignore_lines = [
        s for line in dockerignore.splitlines() if (s := line.strip()) and not s.startswith("#")
    ]
    assert "data/" in dockerignore_lines
    expected_zip = (
        "!materials/ps03/"
        "NEST3-PS-03_AI-Powered_Study_Build_from_Digital_Protocol_to_CRF_and_SDTM_files.zip"
    )
    assert dockerignore_lines[:4] == [
        "materials/*",
        "!materials/ps03",
        "materials/ps03/*",
        expected_zip,
    ]
    all_negations = [line for line in dockerignore_lines if line.startswith("!")]
    assert all_negations == ["!materials/ps03", expected_zip]

    for sample in (
        "organiser_only.xlsx",
        "data/ps03/ORGANISER_ONLY.xlsx",
        "data/ps03/Organizer_Only.xlsx",
        "data/ps03/library_traceability.xlsx",
    ):
        res = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "check-ignore", "-q", sample],
            check=False,
        )
        assert res.returncode == 0, f"Expected .gitignore to ignore {sample}"
