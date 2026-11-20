#!/usr/bin/env python3
"""Regenerate the repository-root SHA256SUMS.txt.

The manifest used to be maintained by hand -- no code in the tree wrote it -- and it
had drifted: on a Linux checkout `sha256sum -c SHA256SUMS.txt` failed for 7 of 74
entries. Five were recorded on a CRLF host and no longer matched the LF-normalised
tree, one (reproducibility/capsule.json) was simply stale against byte-identical
content, and .gitignore had been edited after the manifest was written.

Writing the manifest from code keeps it reproducible: entries are sorted bytewise and
the file is emitted as bytes with explicit LF, so the output does not depend on the
platform that produced it (the same reason WorkflowCapsule.export_tar_gz builds the
capsule's internal manifest as bytes).

Usage:
    python scripts/generate_sha256sums.py            # rewrite SHA256SUMS.txt
    python scripts/generate_sha256sums.py --check    # verify, exit 1 on mismatch
"""
from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path
from typing import List

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST_NAME = "SHA256SUMS.txt"

# Never hashed: the manifest cannot contain its own digest, and caches are not content.
EXCLUDED_NAMES = {MANIFEST_NAME}
EXCLUDED_DIR_PARTS = {".git", "__pycache__", ".pytest_cache"}
EXCLUDED_SUFFIXES = {".pyc", ".pyo"}


def _tracked_files() -> List[str]:
    """Return repository-relative paths to hash, sorted bytewise.

    Prefers `git ls-files` so the manifest covers exactly what is committed. Falls back
    to a filesystem walk (for an exported tarball with no .git) using the same excludes.
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "ls-files", "-z"],
            check=True,
            capture_output=True,
        ).stdout
        paths = [p for p in out.decode("utf-8").split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        paths = [
            str(p.relative_to(REPO_ROOT)).replace("\\", "/")
            for p in REPO_ROOT.rglob("*")
            if p.is_file()
        ]

    kept = [
        p
        for p in paths
        if p not in EXCLUDED_NAMES
        and not any(part in EXCLUDED_DIR_PARTS for part in Path(p).parts)
        and Path(p).suffix not in EXCLUDED_SUFFIXES
    ]
    # Bytewise sort, matching `git ls-files` and `sort` so the order is stable.
    return sorted(kept, key=lambda s: s.encode("utf-8"))


def _manifest_bytes(paths: List[str]) -> bytes:
    lines = []
    for rel in paths:
        digest = hashlib.sha256((REPO_ROOT / rel).read_bytes()).hexdigest()
        # Two spaces: GNU coreutils' binary-mode separator, as `sha256sum -c` expects.
        lines.append(f"{digest}  {rel}")
    return ("\n".join(lines) + "\n").encode("utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify the committed manifest instead of rewriting it",
    )
    args = parser.parse_args()

    paths = _tracked_files()
    generated = _manifest_bytes(paths)
    manifest_path = REPO_ROOT / MANIFEST_NAME

    if args.check:
        if not manifest_path.exists():
            print(f"{MANIFEST_NAME} is missing", file=sys.stderr)
            return 1
        current = manifest_path.read_bytes()
        if current == generated:
            print(f"{MANIFEST_NAME} is up to date ({len(paths)} files)")
            return 0
        current_lines = set(current.decode("utf-8").splitlines())
        generated_lines = set(generated.decode("utf-8").splitlines())
        print(f"{MANIFEST_NAME} is out of date:", file=sys.stderr)
        for line in sorted(generated_lines - current_lines):
            print(f"  + {line}", file=sys.stderr)
        for line in sorted(current_lines - generated_lines):
            print(f"  - {line}", file=sys.stderr)
        return 1

    manifest_path.write_bytes(generated)
    print(f"Wrote {MANIFEST_NAME} ({len(paths)} files)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
