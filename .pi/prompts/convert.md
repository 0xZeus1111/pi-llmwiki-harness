---
description: EPUB/PDF/DOCX 转干净 md 入库 raw/books/
argument-hint: "<文件路径>"
---
用 converter 角色处理 `$1`（`subagent({agent: "converter", task: ...})`）：

- **PDF**：先走 T1 快速预览（`bash scripts/pdf2md.sh`，产出带 `preview: true` 的 md），给我摘要和评估意见，我确认编译后再转 T2 修复入库
- **EPUB/DOCX**：直接转换入库 `raw/books/`

转换完成后问我要不要触发 `/ingest` 编译。
