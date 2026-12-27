# 核验规则代码表与学术诚信边界

## 目录
1. Error 级问题（`ok=False`，必须修复）
2. Warning 级问题（默认 `ok=True`，但应尽量清零或说明）
3. PDF 文本清洗与证据匹配机制
4. 导出编号与格式规则
5. 学术诚信边界

## 1. Error 级问题

| 代码 | 触发条件 | 修复方法 |
| --- | --- | --- |
| `empty_section` | 章节不存在或正文为空 | 用 `import_section.py` 或 `write` 写入正文 |
| `unknown_evidence` | 正文 `[E....]` 在 `state["evidence"]` 中不存在 | 改为真实存在的证据编号，或先 `add-evidence` 入库 |
| `quote_not_found` | 证据卡 `quote` 在 PDF **正文页文本（References/参考文献 标题之前）**中规范化后仍匹配不到（少于 15 规范化字符也不予定位）；仅出现在参考文献列表中的引文也会触发 | 从 PDF 正文重新复制连续原文片段，用 `add-evidence` 补新卡并替换引用；**不要篡改 PDF 文本** |
| `missing_paper` | 证据卡对应的 `paper_id` 不在 `state["papers"]` | 重新 `ingest` 对应 PDF |
| `doi_mismatch` | 开启 `verify --check-doi` 时 Crossref 返回题名/DOI 不匹配（相似度 <0.85），或 Crossref 返回 **HTTP 404（DOI 不存在）** | 核对并修正文献元数据 DOI 或题名；404 说明 DOI 本身无效，必须处理，不会降级为 warning |

## 2. Warning 级问题

| 代码 | 触发条件 | 处理建议 |
| --- | --- | --- |
| `no_citations` | 非豁免章节没有任何 `[E....]` | 引言/方法背景/讨论补充有据引用；结果/摘要/结论确认提纲 `title` 含对应豁免关键词 |
| `outside_outline_evidence` | 引用的证据不在提纲该节 `evidence_ids` 列表内（列表为空时不触发） | 更新提纲 `evidence_ids`（`import_section.py` 默认同步正文引用集合），或换成本节已分配的可用证据 |
| `page_mismatch` | 历史遗留或被手工篡改的证据卡记录的 `page` 与 `quote` 首次命中正文页不同（`add-evidence` 始终自动写入程序定位页码，忽略外部 `page`） | 用脚本把 `state.json` 和 `evidence/Pxxx.json` 的 `page` 改为程序算出的真实页码 |
| `unmatched_number` | 含证据标记的自然段里出现**该段全部引用证据 `quote+claim` 数字合集**都没有的百分比、小数或 ≥10 的整数（按段汇总比对，多证据同段不再互相误报；同一数字每段只报一次） | 若数字仅来自别篇证据，确保该证据也在同段被引用；若是本研究参数/假设，拆到无证据标记的独立段落（按 `\n+` 切分）或写成 `【待填：…】`；切勿硬编数字 |
| `possible_causal_overclaim` | 含“证明/导致/proves”等强因果词而原文无因果表述 | 改成“相关、指示、可能与……有关”等克制措辞 |
| `quote_source_missing` | 找不到 `<WS>/papers/<Pxxx>_pages.json` | 重新用 `ingest` 导入 PDF 以生成页文本缓存 |
| `doi_check_unavailable` | Crossref 网络异常、超时、429 限流或 5xx 重试耗尽导致未完成核对（**不含 404**；`ok` 仍为 True，故 `exported_verified_draft` 也可能带此警告，终审应检查 `warning_count` 和 `doi_checks`） | 网络恢复后重跑 `verify --check-doi` |
| `doi_missing` | 开启 `check_doi` 时文献无 DOI，未做在线核验（本地文献/预印本属正常，`ok` 仍为 True） | 有 DOI 的正式发表文献补上 DOI；预印本/无 DOI 文献确认来源真实后人工说明 |

## 3. PDF 文本清洗与证据匹配机制

位于 `paper_agent/tools/pdf_reader.py`：
- `strip_reference_section`：检测到 `References` / `参考文献` 标题后截断，防止把文献列表里的别人结论当证据。
- `clean_pdf_layout`：NFKC 规范化、去页眉页码与连字符断行；`normalize_for_quote` 进一步压缩空白与标点差异后做子串匹配。
- `quote_page_number`：在规范化后的逐页文本里找首次命中页（1-based），规范化长度 <15 直接返回 None。`ingest` 保存的 `<Pxxx>_pages.json` 已截去 `References/参考文献` 及之后内容（保持页码索引不变），手工补卡、LLM 抽卡与 `verify_section`（加载缓存后再次 `strip_reference_section` 兜底）都在正文页范围内定位；同一引文跨页重复出现时取首次命中页。该定位依赖 PDF 文本层，纯扫描件需先 OCR。
- `split_sentences`：保护 `et al.`、`Fig.` 和人名首字母缩写不被句号误切。
- 离线抽取 `extractive_evidence`：默认 `limit=12`、`score>=1.5`，过滤控制符（如 `\x02`）、DOI/URL、`@`、KEYWORDS、图表标题和参考文献条目；ASCII 关键词用词边界匹配（搜 `DIC` 不会误中 `indicating`）。`ingest --keywords` 传入时覆盖默认词表；也可在工作区放 `domain_keywords.json` 整体替换内置 `DOMAIN_KEYWORDS`。

## 4. 导出编号与格式规则

位于 `paper_agent/workflow.py` 的 `export_outputs`：
- 按 `state["outline"]` 中 `section_id` 顺序输出各节，再追加不在提纲里的其他已写节。
- `[E....]` 按首次出现顺序映射为 `[1]`、`[2]`……；同一 `paper_id` 的多张证据卡共用同一序号。
- 相邻同段编号经 `_merge_numeric_citations` 去重、升序并压缩连续区间（如 `[3][2]` → `[2-3]`；正则只在单行内合并）。
- 参考文献行 `_format_reference_line`：多作者时中文作者（前 3 位含汉字）用“等”，英文用单句点 `et al.`；BibTeX 按论文去重输出。
- `verify_section` 会在报告中写入 `content_sha256`（正文 SHA-256）与 `check_doi`（本次是否开启 DOI 在线核验）。
- **导出闸门**：只有提纲所有章节均已写作、每个已写章节都在 `state["reviews"]` 中且最近核验 `ok=True`、review 的 `content_sha256` 与当前正文哈希一致，且正文无未知证据标记（`[未核验证据 ...]`）时，才导出为 `exported_verified_draft`。以下任一情况都会强制导出为 `exported_draft` 并在 `paper.md` 顶部插入草稿警示与具体原因：提纲有未写章节、只核验了部分已写章节、核验后又改了正文未重验、存在 `ok=False`、从未核验或正文含不存在的 `[E....]`。给 `export` 加 `--require-doi-check` 时，额外要求每节最近一次 review 的 `check_doi` 为 True。
- `verification_report.md` 按当前已写章节顺序汇总其最近 review。`verify` 与 `import_section.py --verify` 在核验未通过（`all_ok=False`）时退出码为 **1**。

## 5. 学术诚信边界

- `download` 未获得全文的候选会写入工作区 `abstract_only_notes.json`（`scope=abstract_only_unverified_fulltext`），只能作为检索/摘要线索，**不得**进入 `papers` 证据池冒充全文精读结论；下载 manifest 见 `download_manifest.json`，检索候选来源 URL 见 `candidates.json`。
- 不承诺查重率或代写造假；协助用户建立可核验的写作流程，投稿前提醒作者本人通读核对专业事实、数据与期刊格式要求。
- 不要把特定项目（例如某海域、某工程、某临床试验）的 PDF、证据卡或实测数据复制进技能目录；技能目录只放通用代码、提示词与规则文档。
