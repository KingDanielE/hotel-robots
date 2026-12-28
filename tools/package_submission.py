#!/usr/bin/env python3
"""Build the submission archive and its SHA-256 file manifest."""

from __future__ import annotations

import hashlib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


ROOT = Path(__file__).resolve().parents[1]
VERSION = (ROOT / "VERSION").read_text(encoding="ascii").strip()
PACKAGE_NAME = f"hotel-robot-operator-{VERSION}"
DIST = ROOT / "dist"
ARCHIVE = DIST / f"{PACKAGE_NAME}.zip"
ARCHIVE_HASH = DIST / f"{PACKAGE_NAME}.zip.sha256"
MANIFEST = ROOT / "MANIFEST.sha256"

INCLUDE = (
    ROOT / ".gitignore",
    ROOT / "VERSION",
    ROOT / "README.md",
    ROOT / "SUBMISSION.md",
    ROOT / "Hotel-Robot-Operator-brief.pdf",
    ROOT / "app",
    ROOT / "atlantic-lift",
    ROOT / "docs",
    ROOT / "logs" / "lift-observations",
    ROOT / "logs" / "acceptance",
    ROOT / "logs" / "guardrails-verification-2026-09-21.json",
    ROOT / "logs" / "guardrails-suite.log",
    ROOT / "logs" / "edge-case-review-2026-09-21.json",
    ROOT / "tests",
    ROOT / "tools",
)

EXCLUDED_PARTS = {"__pycache__", ".pytest_cache", ".mypy_cache", "tmp", "dist", ".git"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}


def submitted_files() -> list[Path]:
    files: set[Path] = set()
    for candidate in INCLUDE:
        if candidate.is_file():
            files.add(candidate)
            continue
        files.update(path for path in candidate.rglob("*") if path.is_file())
    return sorted(
        (
            path
            for path in files
            if not EXCLUDED_PARTS.intersection(path.relative_to(ROOT).parts)
            and path.suffix.lower() not in EXCLUDED_SUFFIXES
            and not path.name.startswith(".env")
        ),
        key=lambda path: path.relative_to(ROOT).as_posix(),
    )


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    files = submitted_files()
    missing = [path for path in INCLUDE if not path.exists()]
    if missing:
        raise SystemExit(f"missing required submission paths: {missing}")

    manifest_text = "\n".join(
        f"{sha256(path)}  {path.relative_to(ROOT).as_posix()}" for path in files
    ) + "\n"
    MANIFEST.write_text(manifest_text, encoding="ascii", newline="\n")

    DIST.mkdir(exist_ok=True)
    with ZipFile(ARCHIVE, "w", compression=ZIP_DEFLATED, compresslevel=9) as archive:
        for path in [*files, MANIFEST]:
            relative = path.relative_to(ROOT).as_posix()
            archive.write(path, f"{PACKAGE_NAME}/{relative}")

    archive_hash = sha256(ARCHIVE)
    ARCHIVE_HASH.write_text(f"{archive_hash}  {ARCHIVE.name}\n", encoding="ascii", newline="\n")
    print(f"archive={ARCHIVE}")
    print(f"files={len(files) + 1}")
    print(f"sha256={archive_hash}")


if __name__ == "__main__":
    main()
