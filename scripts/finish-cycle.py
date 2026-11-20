#!/usr/bin/env python3
"""Coordinator 串行收尾工具：把每次 ingest/batch/update 后的手工收尾固化。

  1. apply-changelog.py --all  — 消费 wiki/.changelog/ 的 pending changelog，确定性更新 index/log
  2. wiki-status.py --json     — 刷新页面计数，验证 index 概要一致
  3. (可选 --shrink) check-sources-shrink.py --working — 校验概念/实体页 sources 未被错误替换
  4. (可选 --lint)  wiki-lint.py — 全站健康检查并落盘 wiki/health/

用法：
  python3 scripts/finish-cycle.py [--shrink] [--lint] [--json]
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(args, cwd=ROOT, capture_output=True, text=True)


def main() -> int:
    ap = argparse.ArgumentParser(description="Coordinator serial finish: changelog → status → (lint).")
    ap.add_argument("--lint", action="store_true", help="run wiki-lint.py after status")
    ap.add_argument("--shrink", action="store_true",
                    help="run check-sources-shrink.py --working (concept/entity sources list regression)")
    ap.add_argument("--json", action="store_true", help="emit machine-readable summary")
    args = ap.parse_args()

    summary: dict[str, object] = {}

    # 0. append 合规检查（compiler 声明的纯追加页不得整页重写）——在消费/归档 changelog 之前跑
    ar = run([sys.executable, "scripts/check-append-compliance.py", "--json"])
    if ar.returncode != 0:
        print(ar.stdout, end="", file=sys.stderr)
        print(ar.stderr, file=sys.stderr)
        return ar.returncode
    apc: dict[str, object] = {}
    if ar.stdout.strip():
        apc = json.loads(ar.stdout)
    n_checked = len(apc.get("checked", []))
    if not args.json:
        if n_checked:
            print(f"[finish-cycle] append-compliance: {n_checked} 页纯追加校验通过")
        else:
            print("[finish-cycle] append-compliance: 无声明，跳过")
    summary["append_compliance"] = {"checked": n_checked, "violations": len(apc.get("violations", []))}

    # 1. 消费 pending changelog
    changelogs = sorted((ROOT / "wiki" / ".changelog").glob("*.json"))
    if changelogs:
        r = run([sys.executable, "scripts/apply-changelog.py", "--all"])
        if args.json:
            summary["changelogs_applied"] = [c.name for c in changelogs]
        else:
            print(r.stdout, end="")
        if r.returncode != 0:
            print(r.stderr, file=sys.stderr)
            return r.returncode
    else:
        summary["changelogs_applied"] = []
        if not args.json:
            print("[finish-cycle] 无 pending changelog")

    # 2. 状态刷新
    r = run([sys.executable, "scripts/wiki-status.py", "--json"])
    if r.returncode != 0:
        print(r.stderr, file=sys.stderr)
        return 1
    st = json.loads(r.stdout)
    summary["status"] = {
        "pages": st.get("total_pages"),
        "sources": st.get("sources"),
        "uncompiled": st.get("uncompiled_files", []),
    }
    if not args.json:
        print(f"[finish-cycle] pages={st.get('total_pages')} sources={st.get('sources')} "
              f"uncompiled={len(st.get('uncompiled_files', []))}")
        for f in st.get("uncompiled_files", []):
            print(f"  - 未编译: {f}")

    # 2b. 可选 sources-shrink 检查（compiler 常见 bug：重写 frontmatter 只写新源、丢旧源）
    if args.shrink:
        r = run([sys.executable, "scripts/check-sources-shrink.py", "--working"])
        if args.json:
            summary["shrink"] = "ok" if r.returncode == 0 else f"issues: {r.stdout.strip()}"
        else:
            print(r.stdout, end="")
        if r.returncode != 0:
            print(r.stderr, file=sys.stderr)
            return r.returncode

    # 3. 可选 lint
    if args.lint:
        from datetime import date
        lr = run([sys.executable, "scripts/wiki-lint.py", "--json"])
        if lr.returncode != 0:
            print(lr.stderr, file=sys.stderr)
            return 1
        lint = json.loads(lr.stdout)
        summary["lint"] = {
            "errors": lint.get("errors"),
            "warnings": lint.get("warnings_count"),
            "health_report": f"wiki/health/{date.today().isoformat()}.md",
        }
        if not args.json:
            print(f"[finish-cycle] lint: errors={lint.get('errors')} "
                  f"warnings={lint.get('warnings_count')} "
                  f"health→ wiki/health/{date.today().isoformat()}.md")

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
