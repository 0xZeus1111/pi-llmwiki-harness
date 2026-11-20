#!/usr/bin/env python3
"""
check-sources-shrink.py — detect concept/entity pages whose 'sources' frontmatter
list was replaced (shrunk) vs HEAD.

Two modes:
  --cached   (default, pre-commit hook): compare staged (index) vs HEAD
  --working  (coordinator 收尾): compare working tree vs HEAD (union of staged+unstaged)

Returns exit code 1 if any page lost sources, 0 otherwise.
"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_DIRS = ("concepts", "entities")


def get_changed_md_files(staged_only: bool) -> list[str]:
    """Return md files in wiki/concepts/ and wiki/entities/ that changed vs HEAD."""
    cmds = [["git", "diff", "--cached", "--name-only", "--diff-filter=ACM"]]
    if not staged_only:
        # Union of staged and unstaged (finish-cycle runs before commit, so
        # compiler/coordinator changes are typically unstaged).
        cmds.append(["git", "diff", "--name-only", "--diff-filter=ACM"])

    paths: set[str] = set()
    for cmd in cmds:
        result = subprocess.run(cmd, capture_output=True, text=True, cwd=REPO_ROOT)
        if result.returncode != 0:
            print(f"check-sources-shrink: git diff failed: {result.stderr}", file=sys.stderr)
            sys.exit(1)
        for line in result.stdout.strip().split("\n"):
            line = line.strip()
            if not line:
                continue
            parts = Path(line).parts
            if len(parts) >= 3 and parts[0] == "wiki" and parts[1] in SOURCE_DIRS:
                paths.add(line)
    return sorted(paths)


def get_head_sources(filepath: str):
    """Extract sources list from HEAD version of a file."""
    result = subprocess.run(
        ["git", "show", f"HEAD:{filepath}"],
        capture_output=True, text=True, errors="replace", cwd=REPO_ROOT,
    )
    if result.returncode != 0:
        return None  # File doesn't exist in HEAD (new file) — skip
    return extract_sources_from_text(result.stdout)


def get_current_sources(filepath: str, working: bool):
    """Extract sources list from either working-tree file (--working) or staged index."""
    if working:
        try:
            with open(filepath, encoding="utf-8") as f:
                return extract_sources_from_text(f.read())
        except OSError:
            return None
    result = subprocess.run(
        ["git", "show", f":0:{filepath}"],
        capture_output=True, text=True, cwd=REPO_ROOT,
    )
    if result.returncode != 0:
        return None
    return extract_sources_from_text(result.stdout)


def extract_sources_from_text(text):
    """Extract the 'sources' list from frontmatter."""
    fm_match = re.match(r"^---\s*\n(.*?)\n---", text, re.DOTALL)
    if not fm_match:
        return None

    fm = fm_match.group(1)
    in_sources = False
    sources = []
    for line in fm.split("\n"):
        stripped = line.strip()
        if stripped.startswith("sources:") and not stripped.startswith("sources: "):
            in_sources = True
            continue
        if stripped.startswith("sources: ") and not stripped.startswith("sources: ["):
            # inline list: "sources: [a, b, c]"
            val = stripped[len("sources: "):].strip()
            if val.startswith("[") and val.endswith("]"):
                sources = [v.strip().strip("\"'") for v in val[1:-1].split(",")]
            in_sources = False
            continue
        if in_sources:
            if stripped.startswith("- "):
                sources.append(stripped[2:].strip())
            elif stripped.startswith("  - "):
                sources.append(stripped[4:].strip())
            elif ":" in stripped and not stripped.startswith("-"):
                break  # New key — stop
            elif not stripped:
                continue
            else:
                break
    return sources


def main():
    ap = argparse.ArgumentParser(description="Detect concept/entity pages whose 'sources' list shrank.")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--cached", action="store_true",
                      help="compare staged vs HEAD (default; pre-commit hook)")
    mode.add_argument("--working", action="store_true",
                      help="compare working tree vs HEAD (coordinator 收尾, finish-cycle --shrink)")
    args = ap.parse_args()

    working = args.working
    staged_only = not working

    files = get_changed_md_files(staged_only)
    if not files:
        return 0

    has_errors = False
    for relpath in files:
        filepath = str(relpath)
        head_sources = get_head_sources(filepath)
        if head_sources is None:
            continue  # New file or no HEAD version
        current_sources = get_current_sources(filepath, working)
        if current_sources is None:
            continue

        # Sources list must be equal or larger, never smaller
        if len(current_sources) < len(head_sources):
            missing = set(head_sources) - set(current_sources)
            if missing:
                print(
                    f"\n❌ {filepath}: sources list shrank from {len(head_sources)} to "
                    f"{len(current_sources)}. Missing: {missing}"
                )
                has_errors = True

    if has_errors:
        print("\n⚠️  Sources list shrink detected in concept/entity pages.")
        print("   This usually means the frontmatter 'sources' was replaced instead of appended.")
        print("   Fix: python3 scripts/wiki-update.py add-source <slug> <missing_source>")
        print("   Or: git checkout -- <file> && re-apply your changes with add-source\n")
        return 1

    return 0


if __name__ == "__main__":
    sys.exit(main())
