---
name: write-research-paper
description: Evidence-grounded academic paper writing with anti-hallucination citation verification, Crossref DOI checking, open-access PDF ingestion, verbatim evidence cards, outline and section drafting, and Markdown/BibTeX export. Use when the user asks to 写论文、生成论文大纲、开题报告、文献综述、撰写或修改引言/材料与方法/结果/讨论/摘要/结论、核查参考文献真假、论文防幻觉引用、补充证据卡，or mentions 调用论文技能、论文 Agent、write research paper, academic writing with verifiable citations.
---

# 证据驱动论文写作技能（write-research-paper）

## 核心铁律（任何模式都必须遵守）

1. 绝不编造文献、DOI、数据、页码或引文。正文引用只能来自工作区 `state.json` 中已入库的证据卡，用 `[E0001]` 形式标注。
2. 证据卡的 `quote` 必须逐字摘自 PDF 正文且能通过程序定位页码；`References/参考文献` 及之后的页面一律不作证据。
3. 只从公开渠道下载全文，不绕过付费墙、不破解验证码；遇到 429 限流停止重试。未获全文的文献只记入 `abstract_only_notes.json`（标明 `scope=abstract_only_unverified_fulltext`），不进入全文证据池、不用作逐字引用来源。
4. 没有实测数据时绝不编造结果：方法写框架并用 `【待填：…】` 标参数，结果写全槽位模板（可配 Excel 回填表），讨论写 A/B 互斥机制分支，待用户数据到位后删定。
5. 每次生成或修改章节后必须运行 `verify`，向用户如实报告错误数与警告数；未通过核验的稿子明确标注为草稿。

## 路径与运行方式

- 技能脚本根目录：`SCRIPTS = <本 SKILL.md 所在目录>/scripts`（`main.py` 与 `import_section.py` 都在其中）。
- 所有论文产物放在**用户当前工作区下的子目录**（例如 `<当前工作区>/<主题简称>_workspace`），通过 `--workspace` 指定；**不要**把论文数据或 `.env` 写进技能安装目录。
- 运行示例（Windows 用 `python`，若环境提供 `python3` 亦可）：
  `python "<SCRIPTS>/main.py" --workspace "<WS>" init --topic "<论文题目>"`
- 依赖：Python 3.10+；`pypdf`（必需），`reportlab`（仅 `demo` 生成合成 PDF 用），可选 `pymupdf` 提升 PDF 解析。

## 模式选择

### 模式 A（默认，无需 API Key）：对话模型主写 + 程序硬核验

适用于单篇或少量论文、需要深度讨论和灵活修改的任务。详细步骤与命令见 [references/workflow-modes.md](references/workflow-modes.md)：

1. `init` 初始化工作区 → `search` 多检索词检索 → Crossref 去重与 DOI 核验 → `select` + `download` 下载开放获取全文（或让用户提供本地 PDF 后用 `ingest --pdf ...` 导入）。
2. 阅读证据与 PDF 原文，挑选支撑各论点的逐字片段；自动抽取不够时，整理 `[{paper_id, claim, quote, locator}]`（**无需传 page**，程序按正文页缓存回填真实页码；`References` 之后内容不入缓存、不可作证据）写入 JSON 文件，执行 `add-evidence --file ...`，并核对返回的 `added` 数量等于输入条数（不匹配会被静默跳过）。
3. 与用户讨论确定提纲（`section_id` 用 `S0, S1...` 顺序；`title` 含“摘要/结果/结论”或英文对应词时自动豁免 `no_citations`）。
4. 你亲自撰写各节 Markdown（自带 `## 标题` 行，句后挂 `[E....]`），保存到临时 `.md` 文件后用 `import_section.py` 导入并核验：
   `python "<SCRIPTS>/import_section.py" --workspace "<WS>" --section S1 --file draft_S1.md --title "1 引言" --verify`
   `--verify` 未通过时脚本退出码为 1，需先看错误数修复。
5. 全部章节**最后一次修改之后**执行全量 `verify --check-doi`（不带 `--section`，失败退出码为 1，须确认 `all_ok=true` 并检查 `warning_count` 与 `doi_checks`），再执行 `export`（要求所有节最近核验必须含 DOI 检查时用 `export --require-doi-check`）。导出器会核对所有已写节都有 `ok=True` 且 `content_sha256` 与当前正文一致，否则强制标记 `exported_draft` 并在文首插入草稿警示。导出文件位于 `<WS>/output/`：`paper.md`（顺序编码 `[1]`，同文献多卡共编号、相邻编号合并）、`references.bib`、`verification_report.md`。

注意：未配置 LLM 时 `main.py write` 只会做句子拼接式“离线组装”，**不要把离线组装结果当成正式论文正文交付**。

### 模式 B（已配置 LLM_API_KEY）：API 自动链路

当用户提供了 `LLM_API_KEY` 和 `LLM_MODEL`（缺一不可）并希望全自动生成时使用。配置方法、命令链路与 API/对话混合策略见 [references/workflow-modes.md](references/workflow-modes.md)。API 生成结果同样必须跑 `verify` 检查。

## 修改与核验规则

- 用户要求调整核验严格度、报错类型、编号合并、参考文献格式或角色提示词时，阅读 [references/customization.md](references/customization.md)，修改后运行单元测试验证：
  `cd "<SCRIPTS>" && python -m unittest discover -s tests -v`
- 遇到核验报错/警告代码（如 `quote_not_found`、`unmatched_number`、`outside_outline_evidence`）时，查阅 [references/verification-and-integrity.md](references/verification-and-integrity.md) 逐项修复，不要靠删除引文掩盖问题。
