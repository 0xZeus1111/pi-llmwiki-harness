#!/usr/bin/env python3
"""Append-compliance check: pages a compiler declared as pure-append must not be rewritten.

Contract: the compiler's changelog JSON (wiki/.changelog/<slug>.json) gains an optional
field `append_only_updates: [slug, ...]` — existing pages the compiler updated purely via
the deterministic append scripts (append-to / add-source / add-link), i.e. additions only.
This script reads *pending* changelogs (finish-cycle calls it BEFORE apply-changelog
archives them) and verifies each declared page's working-tree diff vs HEAD is
additions-only within a deletion tolerance.

If a declared page shows more deletions than tolerance, the compiler almost certainly
rewrote the whole page with Write/Edit instead of appending — the high-cost anti-pattern
this gate exists to catch (a full-page rewrite re-emits the entire page into context and
risks dropping sections).

Usage:
  python3 scripts/check-append-compliance.py                  # scan wiki/.changelog/*.json
  python3 scripts/check-append-compliance.py --changelog F    # single changelog
  python3 scripts/check-append-compliance.py --max-deletions 5
  python3 scripts/check-append-compliance.py --json
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WIKI_DIR = ROOT / "wiki"
CHANGELOG_DIR = WIKI_DIR / ".changelog"

# append-to 会改 frontmatter 的 updated 日期（1 删 1 增），add-source 同理加 sources 行。
# 纯追加页的正常删除行 = 0-2；整页重写 = 删除行≈新增行（几十行级）。
DEFAULT_MAX_DELETIONS = 3


def resolve_slug(slug: str) -> Path | None:
    for subdir in ("sources", "concepts", "entities", "synthesis", "notes"):
        p = WIKI_DIR / subdir / f"{slug}.md"
        if p.exists():
            return p
    p2 = WIKI_DIR / f"{slug}.md"
    return p2 if p2.exists() else None


def diff_stats(path: Path) -> tuple[int, int]:
    """Working-tree additions/deletions of one file vs HEAD (covers staged + unstaged)."""
    rel = path.relative_to(ROOT).as_posix()
    r = subprocess.run(
        ["git", "diff", "--numstat", "HEAD", "--", rel],
        cwd=ROOT, capture_output=True, text=True,
    )
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or f"git diff failed for {rel}")
    total_add = total_del = 0
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        a, d = parts[0], parts[1]
        if a == "-" or d == "-":  # rename marker; skip
            continue
        total_add += int(a) if a.isdigit() else 0
        total_del += int(d) if d.isdigit() else 0
    return total_add, total_del


def check_changelog(cl: Path, max_del: int) -> dict[str, object]:
    """Validate one changelog's append_only_updates declarations."""
    data = json.loads(cl.read_text(encoding="utf-8", errors="ignore"))
    declared = data.get("append_only_updates") or []
    checked: list[dict[str, object]] = []
    violations: list[dict[str, object]] = []
    for slug in declared:
        path = resolve_slug(slug)
        if path is None:
            violations.append({
                "slug": slug,
                "detail": f"append_only_updates 声明的页面不存在：{slug}",
            })
            continue
        add, dele = diff_stats(path)
        entry = {
            "slug": slug,
            "path": str(path.relative_to(ROOT)),
            "additions": add,
            "deletions": dele,
            "ok": dele <= max_del,
        }
        checked.append(entry)
        if dele > max_del:
            entry["detail"] = f"整页重写信号：{dele} 删除行 > 阈值 {max_del}（纯追加应只增不改）"
            violations.append(entry)
    return {"changelog": cl.name, "checked": checked, "violations": violations}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--changelog", help="single changelog JSON path (default: scan wiki/.changelog/*.json)")
    ap.add_argument("--max-deletions", type=int, default=DEFAULT_MAX_DELETIONS,
                    help=f"deletion tolerance per page (default {DEFAULT_MAX_DELETIONS})")
    ap.add_argument("--json", action="store_true", help="emit structured JSON")
    args = ap.parse_args()

    if args.changelog:
        p = Path(args.changelog)
        if not p.is_absolute():
            p = ROOT / p
        changelogs = [p] if p.is_file() else []
        if not changelogs:
            ap.error(f"changelog not found: {args.changelog}")
    else:
        changelogs = sorted(CHANGELOG_DIR.glob("*.json"))

    if not changelogs:
        result: dict[str, object] = {"changelogs_scanned": [], "checked": [], "violations": [], "ok": True}
        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2))
        else:
            print("[append-compliance] 无 pending changelog，跳过")
        return 0

    checked: list[dict[str, object]] = []
    violations: list[dict[str, object]] = []
    for cl in changelogs:
        try:
            r = check_changelog(cl, args.max_deletions)
        except (json.JSONDecodeError, RuntimeError) as e:
            violations.append({"slug": cl.name, "detail": f"changelog 读取失败：{e}"})
            continue
        checked.extend(r["checked"])  # type: ignore[arg-type]
        violations.extend(r["violations"])  # type: ignore[arg-type]

    result = {
        "changelogs_scanned": [c.name for c in changelogs],
        "checked": checked,
        "violations": violations,
        "ok": not violations,
    }

    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        if not checked:
            print(f"[append-compliance] {len(changelogs)} changelog 未声明 append_only_updates，跳过")
        for v in violations:
            print(f"  VIOLATION: {v['slug']} — {v['detail']}")
        if checked and not violations:
            print(f"[append-compliance] {len(checked)} 页纯追加校验通过（最大删除行 {args.max_deletions}）")
        for e in checked:
            print(f"  ok  {e['slug']}: +{e['additions']} / -{e['deletions']}")
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
