# write-research-paper-skill（修订版）

Kimi Work 证据驱动论文写作技能（`write-research-paper`）的核查修复版。

相比原版主要修复：
- 429 立即停止重试；`abstract_only_notes.json` 与 `download_manifest.json` 真正落盘；下载失败自动回退 arXiv PDF 地址
- 证据卡页码由程序自动定位，手填 `page` 不再污染；`References/参考文献` 之后内容在全链路（缓存、LLM/手工补卡、核验）都不作证据
- DOI 在线核验区分 HTTP 404（`doi_mismatch` 错误）与网络/限流异常（warning），无 DOI 给出 `doi_missing` 提示
- 导出闸门核对全节覆盖、正文 `content_sha256` 新鲜度与未知引用标记，改稿不重验不会误标 `exported_verified_draft`；支持 `export --require-doi-check`
- `verify` 与 `import_section.py --verify` 失败时返回退出码 1；多证据同段数字按证据合集比对，减少误报
- 支持工作区 `domain_keywords.json` 与 `ingest --keywords` 覆盖默认词表，去除文档中写死的海洋碳通量写作模板

## 在新电脑一键安装（Windows，无需克隆、无需登录 GitHub）

前提：新电脑已安装并打开过一次 Kimi 桌面端。

### 方式 1：PowerShell 一条命令

打开 PowerShell 运行：

```powershell
irm "https://raw.githubusercontent.com/yystuio/write-research-paper-skill/main/install_from_github.ps1" | iex
```

脚本会自动：下载 `.skill` 包并校验 SHA-256 → 安装到 `%APPDATA%\kimi-desktop\daimon-share\daimon\skills\write-research-paper`（已有同名目录会先备份到 `skills` 之外的 `skill-backups`）→ 运行 23 项单元测试自检。

> 若系统 `python` 缺 `pypdf`/`reportlab` 导致自检失败，先运行 `python -m pip install pypdf reportlab` 再重跑上面命令；也可给脚本传 `-SkillsRoot`、`-PythonExe` 参数。

### 方式 2：让新电脑上的 Kimi 替你安装

在新电脑的 Kimi 对话里发送：

> 请用 PowerShell 运行 `irm "https://raw.githubusercontent.com/yystuio/write-research-paper-skill/main/install_from_github.ps1" | iex` 安装论文技能（若因系统 Python 缺 `pypdf`/`reportlab` 自检失败，请安装依赖后重跑或用可用 Python 跑测试），完成后把自检结果告诉我。

安装完成后**重启 Kimi 桌面端或新开一个对话**，输入 `/write-research-paper` 即可使用（默认模式 A 不需要 API Key）。

## 手动安装（git clone 或下载 ZIP）

```bash
git clone https://github.com/yystuio/write-research-paper-skill.git
```

把仓库里的 `write-research-paper` 文件夹直接复制到 Kimi 技能目录下（即 `...\skills\write-research-paper\SKILL.md`），也可使用仓库根目录的 `install_on_new_pc.ps1` 安装 `write-research-paper-patched.skill`。

## 包校验值

`write-research-paper-patched.skill` SHA-256：
`e6e9323f7cf3149796a07985f43c3dfc74238c8c6b91594d92cf3408e1a28890`
