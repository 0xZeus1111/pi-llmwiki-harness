#!/usr/bin/env python3
"""
wiki-update.py — Deterministic concept/entity page updates (no LLM needed).

Usage:
  # Add one or more sources to a concept page's frontmatter sources list
  python3 scripts/wiki-update.py add-source <slug> <source1> [<source2> ...]

  # Update the 'updated' date field in frontmatter to today
  python3 scripts/wiki-update.py touch <slug>

  # Add a wikilink to the '相关' section
  python3 scripts/wiki-update.py add-link <slug> <target_slug> [--comment "description"]

  # Append content to a section (dedup + auto-touch updated). Compiler does NOT
  # need to read the section first — the script locates the section tail, checks
  # the content isn't already present, inserts, and bumps the updated date.
  python3 scripts/wiki-update.py append-to <slug> <section> <content_file>

The script reads the page, makes the deterministic change, and writes it back.
This replaces 7 re-reads + 5 edit calls with a single script call.
"""

import json
import os
import re
import sys
from datetime import date
from pathlib import Path

WIKI_DIR = Path(__file__).resolve().parent.parent / "wiki"


def resolve_slug(slug):
    """Find a wiki page by slug."""
    # Try direct path
    for subdir in ["sources", "concepts", "entities", "synthesis", "notes"]:
        p = WIKI_DIR / subdir / f"{slug}.md"
        if p.exists():
            return p
        # Also try with subdir prefix
        p2 = WIKI_DIR / f"{slug}.md"
        if p2.exists():
            return p2
    # Try glob
    for md in WIKI_DIR.rglob("*.md"):
        if ".changelog" in md.parts or "health" in md.parts or "index-scopes" in md.parts:
            continue
        if md.stem == slug:
            return md
    return None


def extract_frontmatter(text):
    """Extract frontmatter as lines and body."""
    if not text.startswith("---"):
        return [], text
    end = text.find("---", 3)
    if end == -1:
        return [], text
    front_lines = text[3:end].strip().split("\n")
    body = text[end + 3:].strip()
    return front_lines, body


def parse_frontmatter(lines):
    """Parse YAML-like frontmatter lines into a dict."""
    meta = {}
    current_key = None
    current_list = []
    for line in lines:
        # 兼容两种合法 YAML 列表风格："  - item"（缩进）与 "- item"（无缩进）。
        # 旧版只匹配缩进风格，导致无缩进列表被静默丢弃——add-source 写回时
        # 表现为"替换而非追加"（原 sources 全部丢失，只剩新加的一条）。
        if line.startswith("  - ") or line.startswith("- "):
            if current_key:
                item = line[4:] if line.startswith("  - ") else line[2:]
                current_list.append(item.strip())
        else:
            if current_key and current_list:
                meta[current_key] = current_list
                current_list = []
            if ":" in line:
                key, _, val = line.partition(":")
                current_key = key.strip()
                val = val.strip()
                if val.startswith("[") and val.endswith("]"):
                    meta[current_key] = [v.strip().strip("\"'") for v in val[1:-1].split(",") if v.strip()]
                    current_key = None
                elif val:
                    meta[current_key] = val.strip("\"'")
                    current_key = None
                else:
                    current_list = []
    if current_key and current_list:
        meta[current_key] = current_list
    return meta


def serialize_frontmatter(meta):
    """Serialize meta dict back to YAML-like lines."""
    lines = []
    for key, val in meta.items():
        if isinstance(val, list):
            if val and all(isinstance(v, str) for v in val):
                lines.append(f"{key}:")
                for v in val:
                    lines.append(f"  - {v}")
            elif val:
                lines.append(f"{key}: {json.dumps(val, ensure_ascii=False)}")
            else:
                lines.append(f"{key}: []")
        else:
            lines.append(f"{key}: {val}")
    return lines


def _validate_source_name(name):
    """add-source 只接受 wiki/sources/ 真实存在的源页名（存量约定：裸名无前缀）。
    防护：compiler 事故 2026-12-04——概忪/实体页名被误写进 sources 列表。"""
    if "--force" in sys.argv:
        return name.split("/")[-1]
    clean = name.split("/")[-1] if name.startswith("sources/") else name
    if (WIKI_DIR / "sources" / f"{clean}.md").exists():
        return clean
    for d in ("concepts", "entities", "synthesis", "notes", "decisions", "projects"):
        if (WIKI_DIR / d / f"{clean}.md").exists():
            print(f"Error: '{name}' 是 {d}/ 页，不是源引用（wiki/sources/ 下无此页）。"
                  f"加链接请用 add-link；概念页被本源支撑是改那个概念页的 sources，不是反向。"
                  f"确属特殊命名请 --force。", file=sys.stderr)
            sys.exit(1)
    print(f"Error: wiki/sources/{clean}.md 不存在，无法登记为 source（--force 跳过校验）。",
          file=sys.stderr)
    sys.exit(1)


def cmd_add_source():
    """Add one or more sources to a concept page's frontmatter sources list."""
    args = [a for a in sys.argv[3:] if a != "--force"]
    if len(sys.argv) < 4 or not args:
        print("Usage: python3 scripts/wiki-update.py add-source <slug> <source1> [<source2> ...] [--force]", file=sys.stderr)
        sys.exit(1)

    slug = sys.argv[2]
    source_slugs = [_validate_source_name(s) for s in args]

    path = resolve_slug(slug)
    if not path:
        print(f"Error: page not found: {slug}", file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding="utf-8")
    front_lines, body = extract_frontmatter(text)
    meta = parse_frontmatter(front_lines)

    sources = meta.get("sources", [])
    if isinstance(sources, str):
        sources = [sources]

    added = []
    for source_slug in source_slugs:
        if source_slug not in sources:
            sources.append(source_slug)
            added.append(source_slug)

    if not added:
        print(f"No-op: sources already present in {slug}")
        return

    meta["sources"] = sources
    meta["updated"] = date.today().isoformat()

    new_front = serialize_frontmatter(meta)
    new_text = "---\n" + "\n".join(new_front) + "\n---\n\n" + body + "\n"
    path.write_text(new_text, encoding="utf-8")
    print(f"Updated {path.relative_to(WIKI_DIR.parent)}: added source(s) {', '.join(added)}")


def cmd_touch():
    """Update the 'updated' date to today."""
    if len(sys.argv) < 3:
        print("Usage: python3 scripts/wiki-update.py touch <slug>", file=sys.stderr)
        sys.exit(1)

    slug = sys.argv[2]
    path = resolve_slug(slug)
    if not path:
        print(f"Error: page not found: {slug}", file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding="utf-8")
    front_lines, body = extract_frontmatter(text)
    meta = parse_frontmatter(front_lines)
    meta["updated"] = date.today().isoformat()

    new_front = serialize_frontmatter(meta)
    new_text = "---\n" + "\n".join(new_front) + "\n---\n\n" + body + "\n"
    path.write_text(new_text, encoding="utf-8")
    print(f"Touched {path.relative_to(WIKI_DIR.parent)}: updated → {date.today()}")


def cmd_add_link():
    """Add a wikilink to the '相关' section."""
    if len(sys.argv) < 4:
        print("Usage: python3 scripts/wiki-update.py add-link <slug> <target_slug> [--comment 'description']", file=sys.stderr)
        sys.exit(1)

    slug = sys.argv[2]
    target = sys.argv[3]
    comment = None
    for i, arg in enumerate(sys.argv):
        if arg == "--comment" and i + 1 < len(sys.argv):
            comment = sys.argv[i + 1]

    path = resolve_slug(slug)
    if not path:
        print(f"Error: page not found: {slug}", file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding="utf-8")

    # Check if link already exists
    if f"[[{target}]]" in text:
        print(f"Link [[{target}]] already exists in {slug}, skipping")
        return

    # Find the "相关" section and add after it
    link_line = f"- [[{target}]]"
    if comment:
        link_line += f" — {comment}"

    if re.search(r"^##\s+相关", text, re.MULTILINE):
        # Add after the last existing link
        last_link = list(re.finditer(r"^- \[\[[^\]]+\]\].*$", text, re.MULTILINE))
        if last_link:
            pos = last_link[-1].end()
            text = text[:pos] + "\n" + link_line + text[pos:]
        else:
            # Add right after "## 相关" line
            m = re.search(r"^##\s+相关\s*$", text, re.MULTILINE)
            if m:
                pos = m.end()
                text = text[:pos] + "\n" + link_line + text[pos:]
    else:
        # No "相关" section, append at end
        text = text.rstrip() + "\n\n## 相关\n" + link_line + "\n"

    path.write_text(text, encoding="utf-8")
    print(f"Added link [[{target}]] to {slug}")


# 与 wiki-lint.py PLACEHOLDER_IDIOMS 同步（2026-12-04）：append-to 命中节内的字面占位句清理，
# 避免「回灌了真实内容但占位句仍在」的债累积（见 health 报告占位节不降反平的复盘）。
PLACEHOLDER_IDIOMS = (
    "暂无自己的实践，待 synthesis 回灌",
    "暂无已发现的张力与缺口",
    "待补充外部观点来源",
)


def strip_section_placeholders(section_text: str) -> tuple[str, int]:
    """删除节内字面占位句：整句即占位→删行；占位+真实尾注→只删前缀保留尾注。返回 (新文本, 清理数)。"""
    removed = 0
    out = []
    for ln in section_text.splitlines():
        hit = next((i for i in PLACEHOLDER_IDIOMS if i in ln), None)
        if hit:
            rest = ln.replace(hit, "", 1).strip().lstrip("。，、 ").rstrip()
            removed += 1
            if rest:
                out.append(rest)
            # 纯占位行直接丢弃
            continue
        out.append(ln)
    return "\n" + "\n".join(out) + "\n", removed


def cmd_append_to():
    """Append content to a specific section (dedup + auto-touch updated).

    The compiler writes its addition to a temp file and calls this instead of
    sed-reading the section itself: the script locates the section tail, checks
    the content isn't already present, inserts, and bumps the updated date.
    """
    if len(sys.argv) < 5:
        print("Usage: python3 scripts/wiki-update.py append-to <slug> <section_name> <content_file>", file=sys.stderr)
        sys.exit(1)

    slug = sys.argv[2]
    section = sys.argv[3]
    content_file = Path(sys.argv[4])

    if not content_file.exists():
        print(f"Error: content file not found: {content_file}", file=sys.stderr)
        sys.exit(1)

    content = content_file.read_text(encoding="utf-8").strip()
    if not content:
        print("Error: content file is empty", file=sys.stderr)
        sys.exit(1)

    path = resolve_slug(slug)
    if not path:
        print(f"Error: page not found: {slug}", file=sys.stderr)
        sys.exit(1)

    text = path.read_text(encoding="utf-8")
    front_lines, body = extract_frontmatter(text)
    meta = parse_frontmatter(front_lines)

    # Find the section header in body
    pattern = rf"^##\s+{re.escape(section)}\s*$"
    m = re.search(pattern, body, re.MULTILINE)
    if not m:
        print(f"Error: section '## {section}' not found in {slug}", file=sys.stderr)
        sys.exit(1)

    # Section body: from header to next ## or end of file
    section_start = m.end()
    next_section = re.search(r"^##\s+", body[section_start:], re.MULTILINE)
    if next_section:
        section_end = section_start + next_section.start()
    else:
        section_end = len(body)
    section_text = body[section_start:section_end]

    # Dedup: skip if the exact content block is already in the section
    if content in section_text:
        print(f"No-op: content already present in ## {section} of {slug}, skipped")
        return

    # 占位句清理：本次追加到该节，节内字面占位句即被真实内容取代（确定性搬运，非策展判断）
    if any(i in section_text for i in PLACEHOLDER_IDIOMS):
        cleaned, n_removed = strip_section_placeholders(section_text)
        body = body[:section_start] + cleaned + body[section_end:]
        nxt = re.search(r"^##\s+", body[section_start:], re.MULTILINE)
        section_end = section_start + (nxt.start() if nxt else len(body) - section_start)
        print(f"Cleaned {n_removed} placeholder line(s) from ## {section} of {slug}")

    # Insert content before the next section.
    # 修复 2026-12-04：旧拼接使追加内容与下一个 `##` 标题粘连（只隔一个 \n）——
    # 统一规范化：尾部空行剪齐，content 前后各留恰好一个空行。
    head = body[:section_end].rstrip()
    tail = body[section_end:]
    new_body = (head + "\n\n" + content + "\n\n" + tail.lstrip("\n")) if tail.strip() else (head + "\n\n" + content)

    # Auto-touch updated date in frontmatter
    meta["updated"] = date.today().isoformat()
    new_front = serialize_frontmatter(meta)
    new_text = "---\n" + "\n".join(new_front) + "\n---\n\n" + new_body + "\n"
    path.write_text(new_text, encoding="utf-8")
    print(f"Appended {len(content)} chars to ## {section} in {slug}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print(__doc__.strip())
        sys.exit(0)

    cmd = sys.argv[1]
    handlers = {
        "add-source": cmd_add_source,
        "touch": cmd_touch,
        "add-link": cmd_add_link,
        "append-to": cmd_append_to,
    }
    handler = handlers.get(cmd)
    if handler:
        handler()
    else:
        print(f"Unknown command: {cmd}", file=sys.stderr)
        sys.exit(1)