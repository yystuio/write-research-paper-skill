# 工作流模式详解

## 目录
1. 模式 A：对话主写 + 程序核验（默认）
2. 模式 B：API 自动链路
3. 无实测数据阶段的写作规范
4. 混合提速策略

## 1. 模式 A：对话主写 + 程序核验（默认）

设 `MAIN = <SCRIPTS>/main.py`，`IMP = <SCRIPTS>/import_section.py`，`WS = <用户工作区>/xxx_workspace`。

### 1.1 初始化与检索
```bash
python "<MAIN>" --workspace "<WS>" init --topic "<论文题目>" --language zh
python "<MAIN>" --workspace "<WS>" search --query "<英文关键词组1>" --query "<英文关键词组2>" --sources openalex,crossref --limit 15
python "<MAIN>" --workspace "<WS>" list-candidates --limit 50
python "<MAIN>" --workspace "<WS>" select --ids C001 C003 C005
python "<MAIN>" --workspace "<WS>" download
```
- `search` 内部已对候选做去重并核验 DOI 元数据（Crossref/OpenAlex）；候选来源 URL、`origin`/`origins` 等记录在 `<WS>/candidates.json`（同步存于 `state.json`）。`download` 的逐 URL 尝试记录、下载结果与 SHA-256 写入 `<WS>/download_manifest.json`。
- `download` 按候选 `pdf_url` → `arxiv_id` 推导地址的顺序依次尝试，前一地址失败或返回非 PDF 时自动回退下一地址。无公开直链或所有地址均下载失败的候选会记入 `<WS>/abstract_only_notes.json`（`scope=abstract_only_unverified_fulltext`），仅作摘要线索、不进入 `papers` 证据池；后续成功 `ingest` 对应全文会自动从该清单移除。网络请求遇到 **HTTP 429 立即停止不重试**。
- 用户手头有 PDF 时直接导入（可传 `--keywords` 覆盖默认离线领域词表，或在工作区放 `domain_keywords.json` 替换内置词表）：
```bash
python "<MAIN>" --workspace "<WS>" ingest --pdf "<本地PDF路径>" --title "<题名>" --authors "姓 名" "Second Author" --year 2023 --doi "10.xxxx/xxxxx" --venue "<期刊>" --keywords "<关键词1>" "<关键词2>"
```
`--keywords` 仅在传入时生效（不传则用 `domain_keywords.json` 或内置词表匹配主题词），且只作用于离线抽卡及 LLM 抽卡异常时的兜底。PDF 页文本缓存 `<Pxxx>_pages.json` 仅保留 `References/参考文献` 标题之前的正文页（保持原 1-based 页码索引），手工补卡、LLM 抽卡与核验都在该正文范围内定位引文。扫描版无文本层 PDF 需先自行 OCR，否则无法逐字定位。

### 1.2 补录精确证据卡（重要细节）
`add-evidence` 接收 JSON 数组，元素字段：`paper_id`（必填，如 `P001`）、`claim`（中文或英文概括，不超原文强度）、`quote`（PDF 正文连续逐字片段，规范化后至少 15 字符，建议 1–3 句完整话）、`locator`（可选，如 `p.5, Section 3.2`）。
**无需传 `page` 字段**：程序用 `quote_page_number` 在正文页缓存中定位并写入真实页码；即使传入 `page` 也会被忽略并覆盖，不会污染页码。`page_mismatch` 只会在历史遗留或手工篡改 `state.json` 卡片时出现。
找不到正文逐字原文（含仅出现在参考文献区的片段）、与已有卡 `quote` 重复、或 `paper_id` 不存在时：前两者会被**静默跳过**（`added` 少于输入条数，`added` 字段记录新增数、`evidence_ids` 列出实际编号），第三者会报错退出。因此每次执行后核对返回 JSON 的 `added` 是否等于提交条数；不一致就缩短或重新复制 `quote` 重试。
```bash
python "<MAIN>" --workspace "<WS>" add-evidence --file manual_cards.json
```

### 1.3 撰写并导入章节
1. 与用户确认提纲结构。建议顺序：`S0 摘要`（最后写）、`S1 1 引言`、`S2 2 材料与方法`、`S3 3 结果`、`S4 4 讨论`、`S5 5 结论`。`import_section.py` 按调用先后追加进 `state["outline"]`，`export` 按 `outline` 顺序拼接，所以按论文顺序导入（或最后调整 `state.json` 里 `outline` 列表顺序）。
2. 每个 `.md` 文件**必须自带 `## 标题` 行**（`export` 原样拼接正文，不额外加标题）。句末标引用写 `[E0003]` 或 `[E0003][E0007]`（导出自动变 `[n]` 或 `[n-m]`）。
3. 导入并核验：
```bash
python "<IMP>" --workspace "<WS>" --section S1 --file S1_draft.md --title "1 引言" --goal "阐明背景、缺口与本文目标" --verify
```
- `--evidence-ids` 不传时自动把正文引用的证据设为允许列表，避免 `outside_outline_evidence` 警告。
- `title` 写入提纲，核验器据此判断是否豁免 `no_citations`（标题含“结果/摘要/结论/results/abstract/conclusion”时允许 0 外部引用）。因此结果章 `--title` 务必带“结果”，摘要带“摘要”，结论带“结论”。

### 1.4 终审与导出
```bash
python "<MAIN>" --workspace "<WS>" verify --check-doi
python "<MAIN>" --workspace "<WS>" export --require-doi-check   # 或普通 export
```
- `verify` 在 `all_ok=false` 时返回退出码 **1**（`import_section.py --verify` 未通过也返回 1），但脚本化调用仍建议同时读取输出 JSON 的 `all_ok` 和 `warning_count`。`--check-doi` 下：Crossref 404 或题名相似度 <0.85 报 `doi_mismatch`（error，`ok=False`）；网络/超时/429 未完成报 `doi_check_unavailable`（warning）；无 DOI 报 `doi_missing`（warning）。warning 不会使 `ok` 变 False，需人工复核或说明。
- `export` 的已核验判定：提纲所有章节均已写作，每个已写章节都在最近一次 `verify` 中 `ok=True`，且 review 中的 `content_sha256` 与当前正文完全一致（提纲有未写章节、改稿后不重验、只核验部分章节、存在未知 `[E....]` 标记都会强制标为 `exported_draft` 并加警示横幅）。加 `--require-doi-check` 时还要求每节最近一次 review 带 `check_doi=true`。
输出在 `<WS>/output/`：`paper.md`、`references.bib`、`verification_report.md`。
如需合并用户已有的分章完整稿（含多个 `##` 章节），优先用 `import_section.py` 逐节导入，保证 `state["sections"]`、`reviews` 和 `export` 一致。

## 2. 模式 B：API 自动链路

1. 密钥解析顺序：环境变量 `LLM_API_KEY` / `LLM_MODEL` → `<SCRIPTS>/.env` → `<WS>/.env`（后者仅在前者未设同名变量时生效，见 `paper_agent/llm.py`）。
2. **必须同时设置 `LLM_API_KEY` 和 `LLM_MODEL`**（缺 `LLM_MODEL` 时 `LLMClient.from_env` 返回 None）。可选 `LLM_BASE_URL`（默认 `https://api.openai.com/v1`）、`LLM_TIMEOUT`（默认 120 秒）、`LLM_JSON_MODE=1`。推荐把 `.env` 放在 `<WS>/.env`，不要污染技能目录。
3. 命令链路：
```bash
python "<MAIN>" --workspace "<WS>" outline
python "<MAIN>" --workspace "<WS>" write            # 或 write --section S1
python "<MAIN>" --workspace "<WS>" verify --use-llm # 程序核验 + 独立 LLM 语义审稿
python "<MAIN>" --workspace "<WS>" revise --section S1
python "<MAIN>" --workspace "<WS>" export
```
- 当前 `write_sections` / `verify_sections` 按节串行执行；文献量大需要并发加速时，参考 `references/customization.md` 改造。
- 离线演示自检：`python "<MAIN>" --workspace "<临时目录>" demo`（生成合成 PDF 跑通全流程，不可当真实文献）。

## 3. 无实测数据阶段的写作规范（通用，不限学科）

- **材料与方法**：按用户研究领域给出研究设计（样点/样本/实验组布设原则）、观测或实验流程、核心指标、计算公式/统计模型（公式符号与参数含义必须贴合本领域）和质控方法；仪器/软件型号、实验日期、坐标或样本量等未确定参数一律用 `【待填：…】` 并配“拟采用”。
- **结果**：写成全槽位模板（`【待填：平均值±SD】`、`【待填：效应量及置信区间】` 等），每个结果数字都是槽位；如需回填表，用 `openpyxl` 按本领域数据结构生成 `.xlsx`（如“样本信息、主要指标、分组对比、统计模型”等工作表，具体表名随领域调整）。结果章外部引用可为 0（提纲 `title` 需含“结果/results”）。
- **讨论**：引用已核验证据解释机制框架，但对未出结果的现象写 **A/B 互斥分支**（“若结果显示 X 主导，则支持机制甲[E…]；若 Y 占主导，则指示机制乙[E…]”），拿到数据后删定保留分支。
- **摘要与结论**：等结果数字回填定稿后再写，数字必须与结果章完全一致，不引入外部引用（提纲 `title` 含“摘要/abstract”或“结论/conclusion”豁免 `no_citations`）。

## 4. 混合提速策略

- 本地 Python（检索、DOI 核验、PDF 清洗、逐字定位、编号导出）最快且免费，永远交给程序。
- 对话模型负责提纲取舍、引言/讨论机制逻辑、逐段精修，沟通与返工成本最低。
- 有 API Key 且需批量处理 >30 篇文献时，用 API 并发跑 Reader 抽卡 + Verifier 初审（并自行加 `ThreadPoolExecutor` 或 asyncio），再由程序逐字复核。
