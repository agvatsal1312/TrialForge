"""Allow-list extractor for sanctioned NEST 3.0 PS-03 challenge data.

Never calls ``ZipFile.extractall()``. Never reads, hashes, or extracts the
organiser-only traceability workbook.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import sys
import tempfile
import zipfile
from pathlib import Path, PurePosixPath

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.core.security import SecurityError, assert_safe_path, assert_safe_zip_member  # noqa: E402

DEFAULT_ZIP_PATH = (
    REPO_ROOT
    / "materials"
    / "ps03"
    / "NEST3-PS-03_AI-Powered_Study_Build_from_Digital_Protocol_to_CRF_and_SDTM_files.zip"
)
DEFAULT_OUTPUT_DIR = REPO_ROOT / "data" / "ps03"
MAX_MEMBER_BYTES = 50 * 1024 * 1024
_CHUNK_SIZE = 65_536
_SHA256_RE = re.compile(r"^[0-9a-f]{64}$")

# Explicit allow-list: archive member path -> (relative output path, expected SHA-256).
# Strictly excludes the organiser-only traceability workbook (see docs/DESIGN_DOC.md §4.5).
ALLOWED_FILES: dict[str, tuple[str, str]] = {
    "Collation Lists/Collation Lists/MAL-203_Collation_List.xlsx": (
        "collation_examples/MAL-203_Collation_List.xlsx",
        "0aaacef8de7f5bd1667b3008bde94c9e6f0d805c8cab6a8237a4fbaf9a8869b2",
    ),
    "Collation Lists/Collation Lists/PROS-302_Collation_List.xlsx": (
        "collation_examples/PROS-302_Collation_List.xlsx",
        "421408f7ccb70f6657469c7d6ef3d8acac8427e98814757073d18947307e159f",
    ),
    "Library/Library/Library_CDASH_Metadata.json": (
        "library/Library_CDASH_Metadata.json",
        "7c85205805eaeeb54deb161927888b4454f6dd768d506fac8ffc8abbf6a11026",
    ),
    "Library/Library/Library_CDASH_Metadata.xlsx": (
        "library/Library_CDASH_Metadata.xlsx",
        "4f2697175885178e347e4c8bda79c1c20a75c0fbc4ea6ab63d4d07b355fb891d",
    ),
    "Library/Library/Library_Data_Management_Plan.json": (
        "library/Library_Data_Management_Plan.json",
        "c5fa12590b7e7ce24e94aa350f8740ad7391eece3ba665ade9b366b1ea2d627b",
    ),
    "Library/Library/Library_Data_Management_Plan.xlsx": (
        "library/Library_Data_Management_Plan.xlsx",
        "256af09f2eb0ccf07d6b53894533d22f257d1ded3cbd8a9eee7f18b4c4a98bfc",
    ),
    "Library/Library/Library_Data_Transfer_Agreement.json": (
        "library/Library_Data_Transfer_Agreement.json",
        "5c294c35322e85ad521dc0edf0e446374b510064ebc015f8b7dc72217e78c05e",
    ),
    "Library/Library/Library_Data_Transfer_Agreement.xlsx": (
        "library/Library_Data_Transfer_Agreement.xlsx",
        "1d9488559f90cb19776932dfcfa69bb8df103349ce3e91a9ae94f9ab1bbec398",
    ),
    "Library/Library/Library_Edit_Check_Specification.json": (
        "library/Library_Edit_Check_Specification.json",
        "8fbb4d8885436d59380eeaadd42ee51577c24fc7caec032ca54d1bf2fe2708c3",
    ),
    "Library/Library/Library_Edit_Check_Specification.xlsx": (
        "library/Library_Edit_Check_Specification.xlsx",
        "790514da48177617639012201c66cb538d3d6fc1224c52ea43eb7012271ad90f",
    ),
    "Library/Library/Library_Report_List.json": (
        "library/Library_Report_List.json",
        "5ea3b61d02122eba592f5c6cf9befaffade585dc416fd6e56a2cff2e8a0f030d",
    ),
    "Library/Library/Library_Report_List.xlsx": (
        "library/Library_Report_List.xlsx",
        "9944b3cfc689191dbfcb5e15942fb36a15282c6fbe333750fb2c1d7e9da4be0e",
    ),
    "Library/Library/Library_SDTM_Metadata.json": (
        "library/Library_SDTM_Metadata.json",
        "1038ecb620672828c74a6f8e3c3bf9b7a4452a6e9cefef276c877be3ee1be4f9",
    ),
    "Library/Library/Library_SDTM_Metadata.xlsx": (
        "library/Library_SDTM_Metadata.xlsx",
        "b4b292ea2043aa73139c21897f30edb0a3c3fbeb7ad0bc59c0570c305d01062a",
    ),
    "Library/Library/Library_eCRF_Specification.json": (
        "library/Library_eCRF_Specification.json",
        "26e65c05da725bf5d34b5f30278b03e258c589f0e547e6b0b9475afa24d76fbc",
    ),
    "Library/Library/Library_eCRF_Specification.xlsx": (
        "library/Library_eCRF_Specification.xlsx",
        "b8ea35af03fc7fd18fa6b21eb4dfcb86237b51df81bac3f057137f383b708a17",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/BRCA-304_Protocol_V1.0_ICH-M11.docx": (
        "protocols/BRCA-304_Protocol_V1.0_ICH-M11.docx",
        "b7a0f24bcf4c1f36d3db953b1074b93bf9ed78a3ede5f41f159f261dd73f48e6",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/BRCA-304_USDM_v4_Protocol_V1.0.json": (
        "protocols/BRCA-304_USDM_v4_Protocol_V1.0.json",
        "b8589b219ee905ec703e2f7c3933c5f8d5d6656e82c0e73a6392da2c7715e039",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/CARD-501_Protocol_V1.0_ICH-M11.docx": (
        "protocols/CARD-501_Protocol_V1.0_ICH-M11.docx",
        "ac77780bae7a30e0f618c87eddacd02c495bfbe54c27f6a6c786370b9644e56f",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/CARD-501_Protocol_V2.0_Amendment1_ICH-M11.docx": (
        "protocols/CARD-501_Protocol_V2.0_Amendment1_ICH-M11.docx",
        "5d356562eb697f02ec6ae00c1232f4efa97a199c91b641ee0aeeb4e2be5cc4d4",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/CARD-501_USDM_v4_Protocol_V1.0.json": (
        "protocols/CARD-501_USDM_v4_Protocol_V1.0.json",
        "cf492d134e852205b509a8589c0756212790614cedd20bbd5c0db62287f87bbb",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/CARD-501_USDM_v4_Protocol_V2.0_Amendment1.json": (
        "protocols/CARD-501_USDM_v4_Protocol_V2.0_Amendment1.json",
        "fa7b765d46e345f2d39f837d7879ad3b5594bb84eb67c1eac65475f5c1d5ef26",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/DIAB-401_Protocol_V1.0_ICH-M11.docx": (
        "protocols/DIAB-401_Protocol_V1.0_ICH-M11.docx",
        "c42606d365eec62a2e318347b68b0f6593a667852b97a61f59f2f9769360961e",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/DIAB-401_USDM_v4_Protocol_V1.0.json": (
        "protocols/DIAB-401_USDM_v4_Protocol_V1.0.json",
        "a9f7c06783c078f4f3acf3cab213bd4cbc0de0c159b5903885a9bfb6523ae648",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/MAL-203_Protocol_V1.0_ICH-M11.docx": (
        "protocols/MAL-203_Protocol_V1.0_ICH-M11.docx",
        "75ca9824fd73b624fffc59d0a20a961e11d46588512e811981760cfc3942eb51",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/MAL-203_USDM_v4_Protocol_V1.0.json": (
        "protocols/MAL-203_USDM_v4_Protocol_V1.0.json",
        "e11500e453da7c64ddee03e245f09bb58e36614d6e136fceb7bba3bb8e41a849",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/PROS-302_Protocol_V1.0_ICH-M11.docx": (
        "protocols/PROS-302_Protocol_V1.0_ICH-M11.docx",
        "9b4eeea322deb2940c3e922772b4175c13d400a4ab73f1985bcf7a31fa67bb1b",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/PROS-302_USDM_v4_Protocol_V1.0.json": (
        "protocols/PROS-302_USDM_v4_Protocol_V1.0.json",
        "f20d9caddf1d3e68f0bf2a6ddee9305cb0fa51a44ef76a1caf86d5a21b3a2b6f",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/SMA-201_Protocol_V1.0_ICH-M11.docx": (
        "protocols/SMA-201_Protocol_V1.0_ICH-M11.docx",
        "7ea5dd881fff6c580fbbf7fa6e8322e8d04bc714ae6a2b3859fcf08806d3ab60",
    ),
    "Protocols/Protocols/NEST3.0_Digital_Protocols/SMA-201_USDM_v4_Protocol_V1.0.json": (
        "protocols/SMA-201_USDM_v4_Protocol_V1.0.json",
        "6a513b71ae11d86b0b5ba8a461f83650e0c2d92068c8a5f48df62012846dcda5",
    ),
}


def _validate_allow_list(allow_list: dict[str, tuple[str, str]]) -> None:
    seen_dests: set[str] = set()
    for member, (rel_dest, expected_sha) in allow_list.items():
        assert_safe_zip_member(member)
        assert_safe_zip_member(rel_dest)
        if not _SHA256_RE.fullmatch(expected_sha):
            raise SecurityError(f"Invalid SHA-256 digest in allow-list for {member}: {expected_sha!r}")
        key = rel_dest.replace("\\", "/").lower()
        if key in seen_dests:
            raise SecurityError(f"Duplicate destination path in allow-list: {rel_dest}")
        seen_dests.add(key)


def _index_zip_entries(zf: zipfile.ZipFile) -> dict[str, zipfile.ZipInfo]:
    entries: dict[str, zipfile.ZipInfo] = {}
    seen_norm: dict[str, str] = {}
    dir_names: set[str] = set()

    for info in zf.infolist():
        mode = info.external_attr >> 16
        ftype = stat.S_IFMT(mode)
        if ftype == stat.S_IFLNK:
            raise SecurityError(f"Blocked symlink entry in archive: {info.filename}")
        if ftype and ftype not in (stat.S_IFREG, stat.S_IFDIR):
            raise SecurityError(f"Blocked non-regular entry in archive: {info.filename}")

        norm = info.filename.replace("\\", "/").rstrip("/")
        if info.is_dir():
            dir_names.add(norm)
            continue

        if info.filename in entries or norm in seen_norm:
            raise SecurityError(f"Duplicate archive member detected: {info.filename}")
        seen_norm[norm] = info.filename
        entries[info.filename] = info

    collisions = sorted(set(seen_norm) & dir_names)
    if collisions:
        raise SecurityError(f"Archive contains file/directory name collision(s): {collisions}")
    return entries


def _check_existing_output_safe(output_dir: Path) -> None:
    if not output_dir.exists():
        return
    for existing in output_dir.rglob("*"):
        if existing.is_symlink():
            raise SecurityError(f"Blocked pre-existing symlink in output directory: {existing}")
        if existing.is_file():
            assert_safe_path(existing, base_dir=output_dir)


def _stream_and_verify(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    dest_path: Path,
    expected_sha: str,
    max_bytes: int,
) -> tuple[int, str]:
    """Stream ``info`` to a temp file beside ``dest_path``, enforce byte cap & SHA-256, then atomically replace."""
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256()
    total = 0
    fd, tmp_name = tempfile.mkstemp(prefix=".tf_tmp_", dir=str(dest_path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "wb") as out_f, zf.open(info, "r") as src_f:
            while True:
                chunk = src_f.read(_CHUNK_SIZE)
                if not chunk:
                    break
                total += len(chunk)
                if total > max_bytes:
                    raise SecurityError(
                        f"Archive member exceeds size limit ({max_bytes} bytes): {info.filename}"
                    )
                digest.update(chunk)
                out_f.write(chunk)

        actual_sha = digest.hexdigest()
        if actual_sha != expected_sha:
            raise SecurityError(
                f"SHA-256 mismatch for {info.filename}: expected {expected_sha}, got {actual_sha}"
            )
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, dest_path)
        return total, actual_sha
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _write_json_atomic(path: Path, payload: dict[str, object]) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=".tf_manifest_", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(payload, indent=2) + "\n")
        os.chmod(tmp_path, 0o644)
        os.replace(tmp_path, path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def prepare_data(zip_path: Path, output_dir: Path, *, max_member_bytes: int = MAX_MEMBER_BYTES) -> dict[str, object]:
    """Extract only allow-listed, SHA-256-verified files from ``zip_path``."""
    if not zip_path.is_file():
        raise FileNotFoundError(f"PS-03 archive not found: {zip_path}")

    _validate_allow_list(ALLOWED_FILES)
    _check_existing_output_safe(output_dir)

    extracted: list[dict[str, object]] = []
    skipped: list[str] = []

    with zipfile.ZipFile(zip_path, "r") as zf:
        entries = _index_zip_entries(zf)
        missing = sorted(set(ALLOWED_FILES) - set(entries))
        if missing:
            raise FileNotFoundError(f"Allow-listed files missing from archive: {missing}")

        output_dir.mkdir(parents=True, exist_ok=True)

        for member_name in sorted(entries):
            if member_name not in ALLOWED_FILES:
                skipped.append(member_name)
                continue

            assert_safe_zip_member(member_name)
            rel_dest, expected_sha = ALLOWED_FILES[member_name]
            dest_path = output_dir / PurePosixPath(rel_dest)
            if dest_path.is_symlink():
                raise SecurityError(f"Blocked symlink destination path: {dest_path}")
            assert_safe_path(dest_path, base_dir=output_dir)

            size_bytes, actual_sha = _stream_and_verify(
                zf, entries[member_name], dest_path, expected_sha, max_member_bytes
            )
            extracted.append(
                {
                    "archive_member": member_name,
                    "output_path": rel_dest,
                    "size_bytes": size_bytes,
                    "sha256": actual_sha,
                }
            )

    manifest: dict[str, object] = {
        "source_archive": zip_path.name,
        "extracted_count": len(extracted),
        "skipped_count": len(skipped),
        "files": extracted,
    }
    _write_json_atomic(output_dir / "manifest.json", manifest)
    os.chmod(output_dir, 0o755)
    for child in output_dir.rglob("*"):
        if child.is_dir() and not child.is_symlink():
            os.chmod(child, 0o755)
    return manifest


def main() -> int:
    parser = argparse.ArgumentParser(description="Extract sanctioned PS-03 files using SHA-256 allow-list.")
    parser.add_argument("--zip", type=Path, default=DEFAULT_ZIP_PATH, help="Path to PS-03 nested zip archive.")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT_DIR, help="Output directory for sanitized files.")
    args = parser.parse_args()

    try:
        manifest = prepare_data(args.zip, args.out)
    except (SecurityError, FileNotFoundError, zipfile.BadZipFile) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(
        f"Prepared {manifest['extracted_count']} allow-listed files in {args.out} "
        f"(skipped {manifest['skipped_count']} non-allow-listed file(s))."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
