#!/usr/bin/env python3
"""Coordinator 串行收尾工具：把每次 ingest/batch/update 后的手工收尾固化。

  0.  run-selftest.sh          — safety-guard 拦截链回归单测（非阻断；FAIL/环境缺失 fail-visible，不当通过）
  0b. check-append-compliance.py — compiler 声明的纯追加页不得整页重写（阻断，须在消费 changelog 前跑）
  1.  apply-changelog.py --all — 消费 wiki/.changelog/ 的 pending changelog，确定性更新 index/log
  2.  wiki-status.py --json    — 刷新页面计数，验证 index 概要一致
  2b. wiki-registry.py build   — 检索缓存重建（wiki_query 数据源）
  2d. scope-index.py           — 域内子索引视图重建（T2a，非阻断）
  2c. (可选 --shrink) check-sources-shrink.py --working — 校验概念/实体页 sources 未被错误替换
  3.  (可选 --lint)  wiki-lint.py — 全站健康检查并落盘 wiki/health/（区分新增/存量，--update-baseline 降噪）
  3b. claims-check.py — .claims 证据锚机检 + T1 时间判据（非阻断；执行失败/解析异常 fail-visible）
  3c. (--lint 时) consolidation-queue.py — 消化队列自动触发（D 触发器，非阻断）：
      孤儿/占位增量或存量超阈值 → 落盘 wiki/health/consolidation-queue.md 供派 consolidator
  3e. eval/run-eval.py         — 金标回归（非阻断；MISS 提示复核，执行失败 fail-visible）
  4.  basic-memory reindex     — wiki/ 语义索引增量同步（bm 为语义检索层，失败不阻断）

  步骤编号标签以代码内注释为准（2d/2c 顺序为历史标号，实际执行序是 registry → scope → shrink）。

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
    ap.add_argument("--update-baseline", action="store_true",
                    help="pass through to wiki-lint: 把本次全部问题标为已复核存量（降噪基线）")
    ap.add_argument("--json", action="store_true", help="emit machine-readable summary")
    args = ap.parse_args()

    summary: dict[str, object] = {}

    # 0. safety-guard 单测（拦截链自检，非阻断）：不阻断收尾，但 FAIL/环境缺失必须喊——
    #    「没跑成」不得被读成「拦截链健康」（fail-visible 口径同 E_GUARD_* 告警；
    #    教训：本测试曾因手工步骤+写死版本长期无人跑，2026-12-21 review 发现 A）
    sself = run(["bash", "scripts/run-selftest.sh"])
    if sself.returncode == 0:
        summary["selftest"] = "pass"
        if not args.json:
            print("[finish-cycle] selftest: safety-guard 判定回归 PASS")
    else:
        summary["selftest"] = f"fail/unavailable: rc={sself.returncode}"
        print(f"[finish-cycle] ⚠️ selftest 未通过或未执行（rc={sself.returncode}，非阻断——"
              "但 safety-guard 拦截链契约未验证，勿当作健康）:", file=sys.stderr)
        for line in (sself.stdout + sself.stderr).strip().splitlines()[-5:]:
            print(f"  {line}", file=sys.stderr)

    # 0b. append 合规检查（compiler 声明的纯追加页不得整页重写）——在消费/归档 changelog 之前跑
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

    # 2b. 检索缓存刷新（wiki_query 数据源；wiki-registry 自带过期检测，这里显式重建保鲜）
    r = run([sys.executable, "scripts/wiki-registry.py", "build"])
    if not args.json and r.stdout.strip():
        print(f"[finish-cycle] registry: {r.stdout.strip()}")

    # 2d. 域内子索引重建（T2a，2026-12-04d：scope 不拆库，tag+inbound 两跳归域）——非阻断
    sr = run([sys.executable, "scripts/scope-index.py"])
    if not args.json and sr.stdout.strip():
        print(f"[finish-cycle] {sr.stdout.strip()}")

    # 2c. 可选 sources-shrink 检查（compiler 常见 bug：重写 frontmatter 只写新源、丢旧源）
    if args.shrink:
        r = run([sys.executable, "scripts/check-sources-shrink.py", "--working"])
        if args.json:
            summary["shrink"] = "ok" if r.returncode == 0 else f"issues: {r.stdout.strip()}"
        else:
            print(r.stdout, end="")
        if r.returncode != 0:
            print(r.stderr, file=sys.stderr)
            return r.returncode

    # 3. 可选 lint（只盯新增：存量警告已入 wiki/health/.baseline.json 降噪基线）
    if args.lint:
        from datetime import date
        lint_args = [sys.executable, "scripts/wiki-lint.py", "--json"]
        if args.update_baseline:
            lint_args.append("--update-baseline")
        lr = run(lint_args)
        if lr.returncode != 0:
            print(lr.stderr, file=sys.stderr)
            return 1
        lint = json.loads(lr.stdout)
        summary["lint"] = {
            "errors": lint.get("errors"),
            "new_errors": lint.get("new_errors"),
            "warnings": lint.get("warnings_count"),
            "new_warnings": lint.get("new_warnings"),
            "health_report": f"wiki/health/{date.today().isoformat()}.md",
        }
        if not args.json:
            print(f"[finish-cycle] lint: errors={lint.get('errors')} (🆕{lint.get('new_errors', '?')}) "
                  f"warnings={lint.get('warnings_count')} (🆕{lint.get('new_warnings', '?')}) "
                  f"health→ wiki/health/{date.today().isoformat()}.md")
        if lint.get("new_errors"):
            print("[finish-cycle] ⚠️ 存在新增 ERROR，建议复核或派 qa", file=sys.stderr)
        if args.update_baseline:
            # 降噪基线重写 = 把本轮全部问题标存量，属证据面动作（2026-12-21 review 发现 C）：
            # 不当拦截，但计数可见 + 指审计面，防「烧答卷」无痕
            print(f"[finish-cycle] 📋 降噪基线已重写：当前全部问题标为已复核存量 "
                  f"(errors={lint.get('errors')} warnings={lint.get('warnings_count')}) "
                  f"——审计面：git diff wiki/health/.baseline.json", file=sys.stderr)

    # 3b. claims 证据锚机检（B 阶段，2026-12-04）：非阻断——只报告断链数，供 coordinator 复核。
    #    执行失败/解析异常 fail-visible（2026-12-21 review 发现 B）：不得静默跳过冒充「跑了且没问题」
    cr = run([sys.executable, "scripts/claims-check.py", "--json"])
    if cr.returncode == 0 and cr.stdout.strip():
        try:
            cc = json.loads(cr.stdout)
        except Exception:
            cc = None
        if cc is not None:
            summary["claims"] = {"total": cc["total"], "broken": cc["broken"]}
            if not args.json:
                tag = "全部完好" if not cc["broken"] else f"断链 {cc['broken']}，跑 scripts/claims-check.py 看明细"
                print(f"[finish-cycle] claims: {cc['total']} 条证据锚（{tag}）")
            if cc["broken"]:
                print(f"[finish-cycle] ⚠️ claims 断链 {cc['broken']} 条（不阻断）", file=sys.stderr)
        else:
            summary["claims"] = {"error": "parse"}
            print("[finish-cycle] ⚠️ claims-check 输出解析失败（结果未知，不阻断——勿读成全绿）", file=sys.stderr)
    else:
        summary["claims"] = {"error": f"rc={cr.returncode}"}
        print(f"[finish-cycle] ⚠️ claims-check 执行失败 rc={cr.returncode}（结果未知，不阻断——勿读成全绿）", file=sys.stderr)

    # 3c. 消化队列自动触发（2026-12-04c，Letta dreaming 式事件触发）：
    #     孤儿/占位欠账超阈值 → 输出待消化批次清单，消化 pass 不再依赖人想起来。非阻断
    if args.lint:
        queue_args = [sys.executable, "scripts/consolidation-queue.py"]
        if args.json:
            queue_args.append("--json")
        qr = run(queue_args)
        if qr.returncode == 0 and qr.stdout.strip():
            if args.json:
                try:
                    summary["consolidation_queue"] = json.loads(qr.stdout)
                except Exception:
                    pass
            else:
                print(qr.stdout, end="")
        else:
            print("[finish-cycle] consolidation-queue 失败（不阻断）", file=sys.stderr)

    # 3e. 金标回归（T2b，2026-12-04d）：非阻断——hit 下降 = 本轮编译破坏导航，供 coordinator 拦截。
    #    执行失败/解析异常 fail-visible（同发现 B 口径）：崩掉 ≠ 这一步不存在
    er = run([sys.executable, "eval/run-eval.py", "--json"])
    if er.returncode == 0 and er.stdout.strip():
        try:
            ev = json.loads(er.stdout)
            summary["eval"] = {"n": ev["n"], "hit_at_k": ev["hit_at_k"],
                               "self_sufficient": ev["self_sufficient"]}
            if not args.json:
                print(f"[finish-cycle] eval: hit@{ev['topk']} {ev['hit_at_k']}/{ev['n']}"
                      f" | 自足率 {ev['self_sufficient']}/{ev['n']} → eval/report-*.md")
                if ev["hit_at_k"] < ev["n"]:
                    print("[finish-cycle] ⚠️ 金标题 MISS，本轮改动可能破坏导航，建议复核", file=sys.stderr)
        except Exception:
            summary["eval"] = {"error": "parse"}
            print("[finish-cycle] ⚠️ run-eval 输出解析失败（结果未知，不阻断——勿读成无 MISS）", file=sys.stderr)
    else:
        summary["eval"] = {"error": f"rc={er.returncode}"}
        print(f"[finish-cycle] ⚠️ 金标回归执行失败 rc={er.returncode}（结果未知，不阻断——勿读成无 MISS）", file=sys.stderr)

    # 4. bm 语义索引同步（P3：basic-memory 项目直接索引 wiki/，语义检索层复用 bm，不自建）
    #    非致命：CLI 缺失或失败只提示，不阻断收尾
    import shutil as _shutil
    if _shutil.which("basic-memory"):
        br = run(["basic-memory", "reindex", "-p", "pi-llmwiki"])
        if not args.json:
            if br.returncode == 0:
                print("[finish-cycle] bm: 语义索引增量同步已触发（semantic 检索可用）")
            else:
                print("[finish-cycle] bm: reindex 失败（不阻断；bm 运行时 watcher 会自动补）",
                      file=sys.stderr)
    elif not args.json:
        print("[finish-cycle] bm: 未装 basic-memory CLI，跳过语义索引步骤")

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
