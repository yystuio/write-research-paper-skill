#!/usr/bin/env python3
"""论文写作 Agent 命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from paper_agent.state import ensure_workspace, load_state
from paper_agent.workflow import (
    add_manual_evidence,
    build_outline,
    download_selected,
    export_outputs,
    ingest_pdf,
    revise_section,
    run_demo,
    run_search,
    select_candidates,
    verify_sections,
    write_sections,
)


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument(
        "--workspace",
        default=argparse.SUPPRESS,
        help="工作目录（保存 state.json、PDF、证据、草稿和输出），默认 ./workspace",
    )
    parser = argparse.ArgumentParser(description="证据驱动、引用可核验的论文写作 Agent")
    parser.add_argument("--workspace", default=None, help="工作目录（也可写在子命令后）")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", parents=[common], help="初始化工作区")
    p.add_argument("--topic", default="", help="论文主题")
    p.add_argument("--paper-type", default="research", help="论文类型，如 survey / research")
    p.add_argument("--language", default="zh", help="写作语言，如 zh / en")

    p = sub.add_parser("search", parents=[common], help="检索公开学术 API")
    p.add_argument("--query", action="append", required=True, help="检索词，可多次传入")
    p.add_argument("--sources", default="openalex,crossref", help="逗号分隔：openalex,crossref,arxiv")
    p.add_argument("--limit", type=int, default=10, help="每个检索词、每个来源的最大返回数")

    p = sub.add_parser("list-candidates", parents=[common], help="查看候选文献列表")
    p.add_argument("--limit", type=int, default=50)

    p = sub.add_parser("select", parents=[common], help="人工确认要精读的候选文献")
    p.add_argument("--ids", nargs="*", default=None, help="候选编号，如 C001 C003")
    p.add_argument("--all", action="store_true", help="选择全部候选")

    p = sub.add_parser("download", parents=[common], help="尝试下载已选候选的开放获取 PDF")
    p.add_argument("--ids", nargs="*", default=None, help="候选编号；默认使用 select 选中的全部")

    p = sub.add_parser("ingest", parents=[common], help="导入本地 PDF 并提取证据卡片")
    p.add_argument("--pdf", required=True, help="PDF 文件路径")
    p.add_argument("--candidate-id", default=None, help="关联候选编号以复用元数据")
    p.add_argument("--title", default=None)
    p.add_argument("--authors", nargs="*", default=None)
    p.add_argument("--year", type=int, default=None)
    p.add_argument("--doi", default=None)
    p.add_argument("--venue", default=None)
    p.add_argument("--keywords", nargs="*", default=None, help="离线证据抽取的自定义领域关键词")

    p = sub.add_parser("add-evidence", parents=[common], help="从 JSON 文件手工补充证据卡片")
    p.add_argument("--file", required=True, help="JSON 数组：[{paper_id, claim, quote, locator}]（page 由程序自动定位，无需传入）")

    p = sub.add_parser("outline", parents=[common], help="生成/更新论文提纲")
    p.add_argument("--paper-type", default=None)
    p.add_argument("--language", default=None)

    p = sub.add_parser("write", parents=[common], help="按提纲分节写作（保留 [E....] 内部标记）")
    p.add_argument("--section", default=None, help="只写某一节，如 S1；默认全部")

    p = sub.add_parser("verify", parents=[common], help="核验引用真实性、逐字引文、数字与因果风险")
    p.add_argument("--section", default=None)
    p.add_argument("--check-doi", action="store_true", help="联网调用 Crossref 核对 DOI 与题名")
    p.add_argument("--use-llm", action="store_true", help="额外调用独立 LLM 做语义支持度审查")

    p = sub.add_parser("revise", parents=[common], help="按核验意见修改单节并重新核验（需配置 LLM）")
    p.add_argument("--section", required=True)

    p = sub.add_parser("export", parents=[common], help="导出 paper.md、references.bib 和核验报告")
    p.add_argument("--require-doi-check", action="store_true", help="要求所有章节最近一次核验均带 --check-doi，否则强制标为草稿")
    sub.add_parser("status", parents=[common], help="查看当前工作区状态摘要")

    sub.add_parser("demo", parents=[common], help="完全离线运行端到端演示（默认写入 ./demo_workspace）")

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    default_ws = "demo_workspace" if args.command == "demo" else "workspace"
    root = Path(args.workspace or default_ws).resolve()

    try:
        if args.command == "init":
            state = ensure_workspace(root, args.topic)
            state["paper_type"] = args.paper_type
            state["language"] = args.language
            from paper_agent.state import save_state

            save_state(root, state)
            result = {"workspace": str(root), "status": state["status"], "topic": state["topic"]}
        elif args.command == "search":
            sources = [s.strip() for s in args.sources.split(",") if s.strip()]
            result = run_search(root, args.query, sources, limit=args.limit)
        elif args.command == "list-candidates":
            state = load_state(root)
            rows = []
            for c in state.get("candidates", [])[: args.limit]:
                selected = "★" if c["candidate_id"] in state.get("selected_ids", []) else " "
                rows.append(
                    f"{selected} {c['candidate_id']} | {c.get('year') or '?'} | {c['title'][:70]} | DOI:{c.get('doi') or '-'}"
                )
            print("\n".join(rows) if rows else "暂无候选文献，请先运行 search")
            return 0
        elif args.command == "select":
            selected = select_candidates(root, ids=args.ids, all_results=args.all)
            result = {"selected_ids": selected}
        elif args.command == "download":
            result = download_selected(root, ids=args.ids)
        elif args.command == "ingest":
            result = ingest_pdf(
                root,
                args.pdf,
                title=args.title,
                authors=args.authors,
                year=args.year,
                doi=args.doi,
                venue=args.venue,
                candidate_id=args.candidate_id,
                keywords=args.keywords,
            )
        elif args.command == "add-evidence":
            items = json.loads(Path(args.file).read_text(encoding="utf-8"))
            if not isinstance(items, list):
                raise ValueError("证据文件必须是 JSON 数组")
            result = add_manual_evidence(root, items)
        elif args.command == "outline":
            sections = build_outline(root, paper_type=args.paper_type, language=args.language)
            result = {"sections": sections}
        elif args.command == "write":
            result = {"written_sections": write_sections(root, section_id=args.section)}
        elif args.command == "verify":
            reports = verify_sections(
                root, section_id=args.section, check_doi=args.check_doi, use_llm=args.use_llm
            )
            result = {
                "all_ok": all(r["ok"] for r in reports) and bool(reports),
                "reports": [
                    {
                        "section_id": r["section_id"],
                        "ok": r["ok"],
                        "errors": r["error_count"],
                        "warnings": r["warning_count"],
                    }
                    for r in reports
                ],
            }
        elif args.command == "revise":
            result = {"revised": revise_section(root, args.section), "section_id": args.section}
        elif args.command == "export":
            result = export_outputs(root, require_doi_check=args.require_doi_check)
        elif args.command == "status":
            state = load_state(root)
            result = {
                "topic": state.get("topic"),
                "status": state.get("status"),
                "candidates": len(state.get("candidates", [])),
                "selected_ids": state.get("selected_ids", []),
                "papers": len(state.get("papers", {})),
                "evidence": len(state.get("evidence", [])),
                "outline_sections": len(state.get("outline", [])),
                "written_sections": list(state.get("sections", {}).keys()),
            }
        elif args.command == "demo":
            result = run_demo(root)
        else:
            parser.error(f"未知命令：{args.command}")
            return 2
    except Exception as exc:
        print(f"错误：{exc}", file=sys.stderr)
        return 1

    print(json.dumps(result, ensure_ascii=False, indent=2))
    if args.command == "verify":
        return 0 if result["all_ok"] else 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
