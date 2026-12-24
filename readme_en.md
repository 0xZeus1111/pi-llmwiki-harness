# pi LLM Wiki Harness — a framework where the agent compiles your documents into a wiki

English | **[简体中文](README.md)**

[![CI](https://github.com/0xZeus1111/pi-llmwiki-harness/actions/workflows/ci.yml/badge.svg)](https://github.com/0xZeus1111/pi-llmwiki-harness/actions/workflows/ci.yml)
[![pi ≥1.5.2](https://img.shields.io/badge/pi--ver-%E2%89%A51.5.2-blue)](https://github.com/earendil-works/pi)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow)](LICENSE)

## What problem it solves

Most personal knowledge-base products today use the RAG approach: cut documents into chunks, convert them to vectors, and at question time retrieve the most similar chunks to feed the model. This solves "finding relevant content," but leaves three problems:

1. **The model has to reassemble the answer on every question.** Retrieval returns fragments. When you ask a question that spans multiple documents, the model pieces a complete answer together from fragments — and the result differs from run to run. The same question has to be re-assembled next time too.
2. **Answers are thrown away.** Once a question is answered, nothing is kept. The knowledge base stays a pile of chunks; it never accumulates organized conclusions no matter how much you use it.
3. **No quality check at ingestion.** Wrong, contradictory, and duplicate content all get in. The bigger the base grows, the less you can trust what retrieval returns.

This framework moves the moment of organizing knowledge from "question time" to "ingestion time": every time a new document arrives, the agent reads it once, turns it into structured wiki pages, and keeps those pages maintained. From then on, retrieval works on the organized pages — complete, cross-linked, checked. The original documents are still kept, as citable sources.

## The approach: three-layer architecture

```
raw/ (original documents, never modified)
   ↓ the agent compiles them per the rules in AGENTS.md
wiki/ (organized pages)
   ↓
retrieval, answering questions
```

Pages in the wiki come in four types:

- **Source summary pages** — one page per original document. Each keeps the full line of argument plus the technical content (code, tables), so the page is understandable without reading the original;
- **Concept pages** — one topic across multiple documents; several documents contribute to the same page;
- **Entity pages** — people, tools, projects, organizations;
- **Synthesis pages** — comparisons and conclusions distilled from real user questions.

Compiling one new document is not just writing its summary page: every related concept and entity page gets updated as well — one document typically touches 5 to 15 existing pages: adding links, filling in content, and writing out contradictions found against existing pages.

This workflow has been running in my personal environment for a long time. The base currently holds 1,407 pages: 558 source summaries, 347 concept pages, 163 entity pages, 112 synthesis pages, the rest being working notes and similar pages; the content covers fintech, backend architecture, and AI engineering. This repository is the starting template of that framework — the wiki inside is an empty skeleton.

## Five key features

### 1. Every valuable question adds to the base

In a RAG pipeline, a finished question leaves nothing behind. Here, after the agent answers a valuable question, it suggests saving the answer as a synthesis page; the next similar question is answered on top of the previous conclusion instead of assembled from scratch.

### 2. Quality checks run as programs, not as the model's goodwill

The health of the wiki is checked mechanically by a set of Python scripts, and reports are archived on disk: dead links pointing to pages that don't exist, orphan pages nobody links to, flagged-but-unresolved contradictions, documents never compiled, pages that don't match the template. The role that writes pages and the role that judges them are separate sub-agents (compiler writes, qa judges) — the writer never takes part in passing the work. In addition, there is a hand-written regression question set (`eval/golden.jsonl`): it runs automatically after each compilation batch, checking whether questions that used to have answers can still be found, so quality doesn't silently slide as the base grows. This turns "knowledge base quality" from a subjective feeling into numbers you can re-verify.

### 3. Every conclusion carries its source, with confidence stated

Key claims in an answer must link to their source pages; a conclusion supported by only one document is marked "low confidence" on the spot. Inside concept pages, "views from external sources" and "your own practice" are kept in separate sections, so other people's opinions don't quietly become your own judgment. If you build a knowledge base for investment research or due diligence, you need exactly these two rules.

### 4. How much the agent reads per round stays stable

As the base grows, the most common way an agent fails is reading large files indiscriminately until the context is stuffed and cost runs away. This framework makes hard rules: reading the index file in full is forbidden; to look up a page you first read only its metadata, then read the specific section you need; mechanical work — counting pages, updating the index, appending the log — is done entirely by scripts. At the 1,407-page scale, the token cost of a compilation round stays stable.

### 5. Compatible with your existing retrieval stack — nothing to rebuild

Wiki pages are plain Markdown files. You can feed them as corpus into an off-the-shelf vector + BM25 hybrid search index; because each page is already a complete, organized topic, retrieval quality comes out better than chunked originals would. Pages carry frontmatter metadata and internal links, so the common retrieval needs — fetch a page by ID, read it in full, browse the directory — all have direct counterparts. This framework does not replace the retrieval layer; it improves what retrieval operates on.

## Mechanics: four jobs that used to rely on self-discipline, now done in code

For the features above to hold over time, the enforcement lives outside the prompt: in scripts, extensions, and tests. Each one comes from a real failure:

- **Hand-maintained indexes will develop gaps.** Early versions had the agent edit `index.md` with an editing tool; one edit silently swallowed an adjacent entry, and afterwards we couldn't even tell which entry was missing. Now `index` and `log` can only be written by scripts: the compiler returns a JSON change list, and the closing script replays it entry by entry. The agent never edits these two files directly.
- **Long contexts make template rules get forgotten.** Formatting rules written only in the prompt fall out of the model's attention after dozens of compilation rounds. Those rules now also live in the lint script and get fully re-checked at the end of every cycle; results are compared against a previously reviewed baseline, so only newly appeared problems are reported.
- **Deletion is irreversible.** raw/ is the source of truth; one mistaken `rm` or one `git reset --hard` causes permanent loss. The `safety-guard.ts` extension inspects commands before every tool call: it blocks writes and deletes in raw/ (except raw/books/, the designated landing zone for batch imports), `git push --force`, and `git reset --hard`. The main session and all sub-agents are covered; the interception logic has its own unit tests, run first thing at every closing cycle — the checking machinery checks itself.
- **"Compilation finished" does not mean "compilation broke nothing."** After a batch ingest of 40 documents, without a question set you cannot answer "which previously working answer got worse." The regression set runs automatically at every closing cycle; a hit-rate drop means you shouldn't commit yet.

One more division-of-labor principle: **humans make only two kinds of decisions — what belongs in the base, and how to rule on contested conclusions.** Whether a new concept deserves its own page, which source to believe when two contradict, whether to commit — all decided by the human. Compiling, linking, checking, counting: all left to agents and scripts.

## What one compilation run looks like

```
Drop an article into raw/ → tell the agent "compile this" (or use /ingest)
```

1. **Routing**: the main agent (coordinator) reads only the first few dozen lines to identify the document, finds a candidate list of related pages from the existing wiki, and hands that list plus focus instructions to the compiler sub-agent. The main agent never reads the full text; the full text is read once, during compilation.
2. **Compilation**: the compiler reads the whole document, writes the source summary page, updates the related concept and entity pages, and writes out any contradictions it finds.
3. **Change record**: the compiler returns a change list and writes a changelog JSON; it does not touch `index` or `log` itself.
4. **Closing**: the main agent runs one command, `python3 scripts/finish-cycle.py`. It executes twelve checks in a fixed order: guard unit tests → append-compliance check → replay changes into index/log → page counts → search registry → per-topic directory views → source-page shrink check → full lint → source-annotation check → consolidation queue (which pages are still under-used) → regression question set → search index refresh. Any step failing is reported; only when the report shows newly discovered errors does a qa sub-agent get dispatched for review.
5. **Commit**: after the human confirms, git commit.

Questions (`/query`) feed back into the base too: the agent finds related pages with the `wiki_query` tool, composes an answer with source links, and — if the answer is worth keeping — saves it as a synthesis page.

## What it cannot stop

- **The ceiling on content quality is still the model.** Lint catches dead links, orphan pages, pages that weren't compressed (a page whose line count is no smaller than its source is a clear signal), and missing source annotations — but it cannot tell you "this summary is mediocre." That's why two human checkpoints remain: independent qa review, and the rule that new pages need human confirmation.
- **The guard stops accidents, not deliberate evasion.** Indirect writes via bash variables, or a Python program writing files from inside a process, bypass the tool-call entry point and cannot be caught. Full isolation needs filesystem permissions; this framework stops everyday mistakes.
- **The regression set verifies "findable," not "correct."** Each question checks whether its expected page can be retrieved, and secondarily whether the hit page's source annotations are intact; correctness of the answers themselves relies on human spot checks (the limits are written out in [eval/README.md](eval/README.md)).
- **Compilation costs more than chunking.** One document means a full read plus updates to 5–15 pages — clearly more expensive at ingestion than slicing and vectorizing; and the regression questions have to be written by a human. Whether trading a one-time cost for long-term quality is worth it is a call you make.

## Quick start

Prerequisites: **pi ≥1.5.2, node ≥22.19** (a hard requirement of pi 0.75+ — on node 22.0–22.18 `pi update` refuses to update pi itself, leaving you stuck on an old pi):

```bash
npm install -g --ignore-scripts @earendil-works/pi-coding-agent@latest
pi --version   # must be ≥1.5.2; if already installed but old, run pi update --self
```

If you use nvm, note that global packages live per node version — after upgrading node, reinstall pi under the new version:

```bash
nvm install 22 && nvm alias default 22   # get latest 22.x (≥22.19)
npm install -g --ignore-scripts @earendil-works/pi-coding-agent@latest
```

> Why this floor: the project depends on `pi-subagents@0.91.0` (by Nico Bailon; version-pinned in `.pi/settings.json`, auto-installed by pi once the project is trusted), whose peerDependencies require **Pi ≥1.2.0**. On an older pi the first run crashes with an error that gives no hint of the real cause: `Failed to load extension ... (0, _piCodingAgent.createCodemodeExtension) is not a function` — upgrade node and pi as above.
>
> Also: **do not `npm install -g` the subagent extension manually**. It is declared only in `.pi/settings.json` and pi installs it into `.pi/npm/` (gitignored). If you see `Failed to load extension "…/lib/node_modules/pi-subagents/bundle/index.js"`, a global copy is being picked up — remove it with `npm uninstall -g pi-subagents`. If you forked this template before 2026-12-24 (when it used `@gotgenes/pi-subagents`): after pulling, your role files need a `name` field (see CHANGELOG); a leftover `.pi/npm/node_modules/@gotgenes/` directory is harmless — it won't be loaded.

```bash
# 1. Fork this repo and clone it
git clone <your-fork> my-wiki && cd my-wiki && pi
#    The first time pi runs in this project it asks whether to trust the local resources
#    (use pi -a for non-interactive runs)

# 2. Put your first article into raw/ and tell the agent "compile this", or just use /ingest
```

⚠️ A pitfall you will actually hit: if `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, or `ANTHROPIC_BASE_URL` are already set in your shell environment, they take precedence over the configuration in models.json, causing 401 invalid x-api-key. Add an alias in your shell config to unset the three variables. The interactive `pi` does not handle this for you; the headless dispatcher `run-role.sh` already clears them internally:

```bash
alias pi='env -u ANTHROPIC_API_KEY -u ANTHROPIC_AUTH_TOKEN -u ANTHROPIC_BASE_URL pi'
```

### Prompt templates

| Command | Purpose |
|---|---|
| `/ingest` | Compile new documents in raw/ into wiki pages |
| `/query` | Find related pages, answer with sources, suggest saving the answer back |
| `/batch` | Import an external folder in batches: converter converts formats → batch-compiler groups them → compiler handles each batch |
| `/convert` | Convert EPUB/PDF/DOCX into clean Markdown for ingestion |

## Directory layout

```
pi-llmwiki-harness/
├── AGENTS.md              # compilation rules: architecture, workflow, quality bar (auto-loaded into the system prompt)
├── log.md                 # append-only activity timeline (scripts only)
├── raw/                   # original documents, never modified (safety-guard blocks writes/deletes)
├── wiki/                  # compiled output (empty skeleton in the template)
│   ├── sources/ concepts/ entities/ synthesis/ notes/
│   ├── index.md           # table of contents, maintained by scripts (never read in full; use wiki_query)
│   ├── index-scopes/      # per-topic directory views (script-maintained)
│   ├── health/            # lint reports + reviewed-issue baseline (not counted as pages)
│   └── .changelog/        # compiler change lists, archived after the closing script consumes them
├── templates/页面格式.md   # page-format rules; required reading before writing pages
├── eval/                  # regression question set (auto-run each cycle; see eval/README.md)
├── scripts/               # deterministic scripts: closing chain, lint, counts, views
└── .pi/
    ├── extensions/        # three extensions: status injection, wiki tools, safety guard
    ├── agents/            # five roles: compiler / qa / converter / batch-compiler / consolidator
    ├── prompts/           # /ingest /query /batch /convert
    ├── skills/            # wiki-scripting: script reference, loaded on demand
    └── settings.json      # project dependency declaration (sub-agent dispatch extension)
```

## Where to read more

| To find out | Go to |
|---|---|
| Full workflow and quality standards | [AGENTS.md](AGENTS.md) |
| Script parameters and the changelog JSON format | `.pi/skills/wiki-scripting/SKILL.md` |
| How pages are written and what the pass bar is | [templates/页面格式.md](templates/页面格式.md) |
| Role definitions and dispatch | `.pi/agents/*.md` + `scripts/run-role.sh` |
| How the regression questions are authored | [eval/README.md](eval/README.md) |
| What the guard blocks, and how it's tested | `.pi/extensions/safety-guard.ts` + `scripts/test-safety-guard.mts` |
| Exporting a redacted public version | `bash scripts/export-public.sh` |
| How to contribute, what gates a PR must pass | [CONTRIBUTING.md](CONTRIBUTING.md) (Chinese) |
| Trust model and declared security limits | [SECURITY.md](SECURITY.md) |
| Behavior breaks between versions (read before upgrading) | [CHANGELOG.md](CHANGELOG.md) |

## Next steps

1. **Compile your first document**: run one article through the full `/ingest` → closing → commit cycle
2. **Build your own regression set**: after compiling 10+ documents, write a few questions to `eval/golden.jsonl` that only your base can answer
3. **Optional add-ons**: a semantic-search extension (useful for cross-project memory), and an extension that caps per-round token usage

## Project status

Pre-1.0; `main` is the release surface, and consumer-visible behavior breaks are recorded in [CHANGELOG.md](CHANGELOG.md). Contributions: see [CONTRIBUTING.md](CONTRIBUTING.md) (Chinese; issues and PRs in English are welcome). Open-ended questions: [Discussions](https://github.com/0xZeus1111/pi-llmwiki-harness/discussions). Vulnerabilities: private report per [SECURITY.md](SECURITY.md).

## License

MIT
