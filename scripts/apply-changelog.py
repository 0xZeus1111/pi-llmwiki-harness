#!/usr/bin/env python3
"""apply-changelog.py — 消费 compiler 产出的 changelog JSON，确定性更新 index + log。

灵感：Mark Erikson 的 subtask-handoffs「读后即归档」——compiler 只写一个 JSON 到
wiki/.changelog/，coordinator 跑本脚本完成 index 行 + log 条目的确定性搬运，再把
已处理文件归档到 wiki/.changelog/processed/（不污染共享结构）。

changelog JSON 契约（compiler 每次 ingest 末尾产出）：
{
  "operation": "ingest",                  // ingest / query / lint / batch / update / consolidate / "query → synthesis"（合法值清单权威：skill changelog 契约）
  "theme": "编译 Mark Erikson 系列两篇",    // log 条目主题
  "description": "……",                     // log 条目描述（一句话）
  "when": "2026-10-09 15:31",              // 可选，默认取 apply 时刻
  "added_sources": ["slug1", "slug2"],     // 新增 source 页 → index Sources 行 + 计数
  "added_concepts": [                      // 新增概念页 → index Concepts 行（可选）
    {"slug": "内网穿透", "summary": "一句话", "confidence": "low", "source_count": 1}
  ],
  "added_entities": [                      // 新增实体页 → index Entities 行（可选）
    {"slug": "ssh", "type": "tool", "summary": "一句话"}
  ],
  "modified_pages": ["concept-a", "entity-b"],  // 涉及的其他页面 → log 涉及页面
  "added_syntheses": [                       // 新增 synthesis 页 → index Synthesis 行（可选）
    {"slug": "页名", "summary": "一句话结论"}
  ],
  "claims": [                                // 反述自校产出的源页核心主张 → 落 wiki/.claims/<slug>.jsonl
    {"claim": "带方向性的断言", "type": "causal|comparative|numeric|attribution",
     "evidence": {"file": "raw/xxx.md 或 wiki/...", "lines": "12-18", "quote": "原文片段"},
     "page": "可选，默认首个 added_source"}
  ],
  "operations": [                            // 确定性页面操作，apply 时串行重放（并发安全网）
    {"op": "add-source", "page": "concepts/X", "sources": ["s1", "s2"], "force": false},
    {"op": "append-to",  "page": "X", "section": "外部观点", "file": "wiki/.changelog/payloads/<stem>/01.md"},
    {"op": "add-link",   "page": "X", "target": "Y", "comment": "可选"},
    {"op": "touch",      "page": "X"}
  ]
}

用法：
  python3 scripts/apply-changelog.py wiki/.changelog/<file>.json
  python3 scripts/apply-changelog.py --all    # 处理 wiki/.changelog/ 下全部待处理 JSON

脚本只做确定性搬运；策展判断（是否值得建页、一句话结论措辞）仍在 coordinator。
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import re
import sys
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent.parent
CHANGELOG_DIR = BASE / "wiki" / ".changelog"
PROCESSED_DIR = CHANGELOG_DIR / "processed"
PAYLOADS_DIR = CHANGELOG_DIR / "payloads"
CLAIMS_DIR = BASE / "wiki" / ".claims"
WIKI_UPDATE = BASE / "scripts" / "wiki-update.py"
REQUIRED = {"operation", "theme", "description", "added_sources"}


def load_sibling(name: str):
    """按文件路径加载同目录脚本（文件名含连字符，无法直接 import）。"""
    path = Path(__file__).resolve().parent / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


LOG_APPEND = load_sibling("log-append")
INDEX_ADD_SOURCE = load_sibling("index-add-source")


def load_changelog(path: Path) -> dict:
    if not path.exists():
        print(f"Error: changelog not found: {path}", file=sys.stderr)
        raise SystemExit(1)
    with path.open(encoding="utf-8") as f:
        data = json.load(f)
    missing = REQUIRED - set(data)
    if missing:
        print(f"Error: {path.name} 缺字段 {sorted(missing)}", file=sys.stderr)
        raise SystemExit(1)
    return data


def replay_operation(op: dict, dry_run: bool) -> tuple[bool, str]:
    """重放一条确定性页面操作（复用 wiki-update.py 的校验与幂等语义）。
    返回 (ok, 描述行)。四个原语全部幂等：失败重跑安全。"""
    kind = op.get("op")
    page = op.get("page")
    if not kind or not page:
        return False, f"op 缺字段: {op}"
    if kind == "touch":
        argv = ["touch", page]
    elif kind == "add-source":
        srcs = op.get("sources", [])
        if not srcs:
            return False, "add-source 缺 sources"
        argv = ["add-source", page, *srcs]
        if op.get("force"):
            argv.append("--force")
    elif kind == "add-link":
        if not op.get("target"):
            return False, "add-link 缺 target"
        argv = ["add-link", page, op["target"]]
        if op.get("comment"):
            argv += ["--comment", op["comment"]]
    elif kind == "append-to":
        if not op.get("section") or not op.get("file"):
            return False, "append-to 缺 section/file"
        f = Path(op["file"])
        if not f.is_absolute():
            f = BASE / f
        if not f.exists():
            return False, f"append-to payload 不存在: {op['file']}"
        argv = ["append-to", page, op["section"], str(f)]
    else:
        return False, f"未知 op: {kind}"
    if dry_run:
        return True, f"[ops] would run: wiki-update.py {' '.join(argv)}"
    import subprocess
    r = subprocess.run([sys.executable, str(WIKI_UPDATE), *argv],
                       capture_output=True, text=True)
    if r.returncode != 0:
        return False, f"wiki-update.py {argv[0]} 失败: {(r.stderr or r.stdout).strip()}"
    return True, f"[ops] {kind} {page}: {r.stdout.strip().splitlines()[0] if r.stdout.strip() else 'ok'}"


def check_claim_evidence(c: dict) -> list[str]:
    """机检 claim 证据锚：file 存在 / lines 在范围内 / quote 可在该区间寻回（空白归一）。
    返回警告列表（软失败：不阻断落盘，锚错的 claim 仍入库但标记，供 B 阶段人工跳查）。"""
    warns = []
    ev = c.get("evidence")
    if isinstance(ev, str):
        if ev:
            return [f"evidence 为旧式字符串（'{ev[:30]}…'），建议升级为 {{file, lines, quote}}"]
        return ["evidence 缺失——该 claim 无锚点，机检/跳查均不可达"]
    if not isinstance(ev, dict):
        return ["evidence 类型不合法（应为对象）"]
    f = BASE / ev.get("file", "")
    if not ev.get("file") or not f.exists():
        warns.append(f"evidence.file 不存在: {ev.get('file')}")
        return warns
    text = f.read_text(encoding="utf-8", errors="ignore")
    file_lines = text.splitlines()
    rng = str(ev.get("lines", ""))
    lo, hi = 1, len(file_lines)
    if rng:
        try:
            if "-" in rng:
                lo, hi = (int(x) for x in rng.split("-", 1))
            else:
                lo = hi = int(rng)
        except ValueError:
            warns.append(f"evidence.lines 无法解析: {rng}")
            return warns
        if hi > len(file_lines):
            warns.append(f"evidence.lines {rng} 超文件行数 {len(file_lines)}")
        elif lo < 1 or lo > hi:
            warns.append(f"evidence.lines 非法区间: {rng}")
    quote = ev.get("quote", "")
    if quote:
        norm = lambda s: re.sub(r"[\s`*_]+", "", s)  # 同 claims-check：跨 code span 边界不误断
        window = "\n".join(file_lines[max(lo - 1, 0): min(hi, len(file_lines))])
        if norm(quote) not in norm(window) and norm(quote) not in norm(text):
            warns.append(f"evidence.quote 在锚点区间未寻回（file={ev['file']}, lines={rng}）——可能锚错或转述")
    return warns


def apply_one(path: Path, dry_run: bool = False) -> str:
    data = load_changelog(path)
    added_sources = data.get("added_sources", [])
    modified = list(data.get("modified_pages", []))
    lines = []

    # 0) 确定性操作重放（并发安全网：概念/实体页共享改动在此串行落地）
    ops_failed = False
    for op in data.get("operations", []):
        ok, desc = replay_operation(op, dry_run)
        lines.append(desc)
        if not ok:
            print(f"Error: operation 重放失败，中止该 changelog：{path.name}\n  {desc}", file=sys.stderr)
            ops_failed = True
            break
        pg = str(op.get("page", "")).split("/")[-1]
        if pg and pg not in modified and pg not in added_sources:
            modified.append(pg)
    if ops_failed:
        return "\n".join(lines)

    # 1) 新增 source 页 → index 行 + 计数同步
    for slug in added_sources:
        try:
            summary = INDEX_ADD_SOURCE.add_source_row(slug, dry_run=dry_run)
        except SystemExit:
            print(f"Error: add_source_row 失败，中止该 changelog：{path.name}", file=sys.stderr)
            return "\n".join(lines)
        lines.append(f"[index] {summary.splitlines()[0]}")

    # 1b) 新增概念/实体页 → index Concepts/Entities 行（可选）
    for c in data.get("added_concepts", []):
        summary = INDEX_ADD_SOURCE.add_concept_row(
            c["slug"], c.get("summary", ""), c.get("confidence", "low"),
            c.get("source_count", 1), dry_run=dry_run,
        )
        lines.append(f"[index] {summary.splitlines()[0]}")
    for e in data.get("added_entities", []):
        summary = INDEX_ADD_SOURCE.add_entity_row(
            e["slug"], e.get("type", ""), e.get("summary", ""), dry_run=dry_run,
        )
        lines.append(f"[index] {summary.splitlines()[0]}")

    # 1c) 新增 synthesis 页 → index Synthesis 行（可选）
    for s in data.get("added_syntheses", []):
        today = datetime.now().date().isoformat()
        summary = INDEX_ADD_SOURCE.add_table_row(
            "Synthesis", s["slug"],
            f"| [[{s['slug']}]] | {s.get('summary', '')} | {today} |", dry_run=dry_run,
        )
        lines.append(f"[index] {summary.splitlines()[0]}")

    # 1d) claims（反述自校产物）→ wiki/.claims/ JSONL 落盘，供 claims 机检 lint 消费
    claims = data.get("claims", [])
    if claims:
        default_page = added_sources[0] if added_sources else path.stem
        if not dry_run:
            CLAIMS_DIR.mkdir(parents=True, exist_ok=True)
            ts = datetime.now().strftime("%Y-%m-%d %H:%M")
            with (CLAIMS_DIR / f"{path.stem}.jsonl").open("a", encoding="utf-8") as f:
                for i, c in enumerate(claims):
                    for w in check_claim_evidence(c):
                        print(f"  claims-warn [{i}] {w}", file=sys.stderr)
                    entry = dict(c)
                    entry.setdefault("page", default_page)
                    entry["_ts"] = ts
                    f.write(json.dumps(entry, ensure_ascii=False) + "\n")
        lines.append(f"[claims] {len(claims)} 条 → wiki/.claims/{path.stem}.jsonl")

    # 1e) projects/decisions 工作记录页 → index 自动注册（幂等；注册盲区闭环 2026-12-04）
    for pg in modified:
        kind = "project" if str(pg).startswith("projects/") else (
            "decision" if str(pg).startswith("decisions/") else None)
        if not kind:
            continue
        wl_slug = str(pg).split("/")[-1]
        try:
            s = INDEX_ADD_SOURCE.add_worklog_row(kind, wl_slug, dry_run=dry_run)
        except SystemExit:
            lines.append(f"[index] skip {wl_slug}（页未找到）")
            continue
        first = s.splitlines()[0]
        if "已存在" not in first:
            lines.append(f"[index] {first}")

    # 2) log 条目
    pages = ", ".join(f"[[{s}]]" for s in added_sources + modified)
    when = data.get("when")
    header = LOG_APPEND.append_entry(
        data["operation"], data["theme"], data["description"], pages, when=when,
        dry_run=dry_run,
    )
    lines.append(f"[log] {header}")

    # 3) 归档（dry-run 不归档）；payloads 随 changelog 一起迁入 processed/ 保可审计
    if not dry_run:
        PROCESSED_DIR.mkdir(parents=True, exist_ok=True)
        dest = PROCESSED_DIR / path.name
        path.replace(dest)
        lines.append(f"[archive] → {dest.relative_to(BASE)}")
        payload_dir = PAYLOADS_DIR / path.stem
        if payload_dir.is_dir():
            dest_pl = PROCESSED_DIR / "payloads" / path.stem
            dest_pl.parent.mkdir(parents=True, exist_ok=True)
            payload_dir.replace(dest_pl)
            lines.append(f"[archive] payloads → {dest_pl.relative_to(BASE)}")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("path", nargs="?", type=Path, help="changelog JSON 文件路径")
    parser.add_argument("--all", action="store_true", help="处理 wiki/.changelog/ 下全部 *.json")
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    if args.all:
        if not CHANGELOG_DIR.exists():
            print(f"Error: {CHANGELOG_DIR} 不存在", file=sys.stderr)
            return 1
        files = sorted(CHANGELOG_DIR.glob("*.json"))
        if not files:
            print("没有待处理的 changelog JSON")
            return 0
        for f in files:
            print(f"=== {f.name} ===")
            print(apply_one(f, dry_run=args.dry_run))
        return 0

    if not args.path:
        parser.error("需要 <path> 或 --all")
    print(apply_one(args.path, dry_run=args.dry_run))
    return 0


if __name__ == "__main__":
    sys.exit(main())
