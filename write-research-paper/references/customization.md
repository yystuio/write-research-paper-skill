# 技能维护与修改指南

当用户要求“修改论文技能 / 调整核验规则 / 改提示词 / 加并发 / 换导出格式”时，按本文件定位修改，并在修改后运行测试与重新打包（如用户需要 `.skill` 分发包）。

## 1. 技能目录结构

```
write-research-paper/
├── SKILL.md                          # 触发描述（frontmatter）与核心流程
├── scripts/
│   ├── main.py                       # CLI 入口与参数定义
│   ├── import_section.py             # 对话撰写章节导入工具
│   ├── paper_agent/
│   │   ├── llm.py                    # OpenAI 兼容 HTTP 客户端、.env 读取、extract_json
│   │   ├── state.py                  # 目录结构、state.json 读写、read_prompt（找 ../prompts）
│   │   ├── workflow.py               # 检索/下载/入库/提纲/写作/核验/导出主流程
│   │   └── tools/
│   │       ├── search.py             # OpenAlex/Crossref/arXiv 检索、去重、BibTeX、Crossref DOI 核验
│   │       ├── pdf_reader.py         # PDF 清洗、参考文献截断、断句、逐字定位、离线抽卡
│   │       └── verify_citations.py   # 程序核验规则与严重程度
│   ├── prompts/                      # LLM 角色提示词（Planner/Reader/Writer/Verifier）
│   ├── templates/latex_article/main.tex
│   └── tests/                        # unittest 测试（当前 23 项基线，含 test_integrity_fixes.py）
└── references/                       # 流程、核验代码表、本维护指南
```

## 2. 常见修改点

- **改触发场景**：编辑 `SKILL.md` 顶部 `description`（保留 `name` 不变，或同步重命名目录并告知用户新调用名）。只保留 `name` 和 `description` 两个 frontmatter 字段。
- **改 4 个角色行为**：直接编辑 `scripts/prompts/planner.md`、`reader.md`、`writer.md`、`verifier.md`；`state.read_prompt` 从 `scripts/prompts/` 读取。保持提示词要求的 JSON 字段与 `workflow.py` 中读取的键一致（如 Writer 必须返回 `markdown`、`gaps`）。
- **改离线抽卡数量/分数阈值**：`paper_agent/tools/pdf_reader.py` 中 `extractive_evidence` 的默认 `limit` 与 `score` 过滤条件。
- **换领域词表（不改源码）**：在工作区放 `domain_keywords.json`（字符串数组）替换 `_topic_keywords` 的默认词表，或 `ingest --keywords` 逐次覆盖（仅离线抽卡与 LLM 兜底使用；LLM Reader 正常时不读该词表）。
- **改逐字匹配最短长度**：`pdf_reader.py` 的 `quote_page_number`（当前要求规范化后 ≥15 字符）。
- **改数字/因果/豁免规则**：`paper_agent/tools/verify_citations.py` 的 `verify_section`。修改 `no_citations` 豁免关键词时同步更新 `tests/test_core.py` 中的豁免测试。
- **改参考文献格式与编号合并**：`paper_agent/workflow.py` 的 `_format_reference_line`、`_merge_numeric_citations` 和 `export_outputs`。
- **给 API 链路加并发**：在 `workflow.py` 的 `build_outline`/`write_sections`/`verify_sections` 外层用 `concurrent.futures.ThreadPoolExecutor` 包装独立的 LLM 调用（注意 `state.json` 的整体读-改-写语义仍非事务安全，尽管底层已改用独立临时文件原子替换避免 `.tmp` 互相覆盖，仍应在主线程收集结果后统一写 `state` 与 `save_state`；LLMClient 每次调用独立构造或确认无共享可变状态）。CLI 并发参数加在 `main.py` 的 `write` / `verify` 子命令上（如 `--workers 4`）。
- **核验/导出严格度相关代码位置**：`verify_citations.py`（`content_sha256`、`check_doi`、DOI 错误/警告分级）、`workflow.py` 的 `export_outputs`（全节覆盖与哈希新鲜度闸门）、`main.py`（`verify` 与 `export --require-doi-check` 退出码/参数）。

## 3. 修改后必做验证

```bash
cd "<SCRIPTS>"
python -m unittest discover -s tests -v
python main.py --workspace "<临时测试目录>" demo
```
全部测试通过（当前基线 23 项）且 `demo` 跑通后再交付；临时测试目录放在用户工作区临时文件夹并在验证后删除。

## 4. 同步更新分发包

若用户需要 `.skill` 文件用于分享或重装，将技能根目录（含顶层文件夹 `write-research-paper/`）重新压缩为 zip 并改后缀为 `.skill`（排除 `__pycache__`、`.pyc` 和任何 `.env`），保存到用户当前工作区。
