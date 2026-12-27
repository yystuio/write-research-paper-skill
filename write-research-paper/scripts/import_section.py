#!/usr/bin/env python3
"""把对话模型撰写好的带 [E....] 标记章节导入论文工作区，纳入核验与导出。

用法：
    python import_section.py --workspace <工作区目录> --section S1 \
        --file section_S1.md --title "1 引言" --goal "阐述研究背景与科学问题" --verify
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from paper_agent.state import load_state, paths, record_history, save_state, utc_now
from paper_agent.tools.verify_citations import extract_evidence_ids
from paper_agent.workflow import verify_sections


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="导入对话模型撰写的章节草稿（含 [E....] 标记）")
    parser.add_argument("--workspace", required=True, help="论文工作区目录（含 state.json）")
    parser.add_argument("--section", required=True, help="章节编号，如 S0、S1")
    parser.add_argument("--file", required=True, help="Markdown 文件路径，正文需自带 ## 标题行")
    parser.add_argument("--title", default=None, help="提纲中的章节标题；缺省取正文首个 Markdown 标题")
    parser.add_argument("--goal", default=None, help="本节写作目标；更新已有节时缺省保留原 goal")
    parser.add_argument("--evidence-ids", nargs="*", default=None,
                        help="本节允许引用的证据编号；缺省自动收集正文引用的全部 [E....]")
    parser.add_argument("--verify", action="store_true", help="导入后立即运行程序核验")
    args = parser.parse_args(argv)

    root = Path(args.workspace).resolve()
    md_path = Path(args.file).resolve()
    if not md_path.exists():
        print(f"错误：文件不存在 {md_path}", file=sys.stderr)
        return 1
    markdown = md_path.read_text(encoding="utf-8").strip()
    if not markdown:
        print("错误：章节文件为空", file=sys.stderr)
        return 1

    state = load_state(root)
    cited = extract_evidence_ids(markdown)
    title = args.title
    if not title:
        for line in markdown.splitlines():
            if line.lstrip().startswith("#"):
                title = line.lstrip().lstrip("#").strip()
                break
    title = title or args.section

    outline = state.setdefault("outline", [])
    entry = next((s for s in outline if s.get("section_id") == args.section), None)
    if entry is None:
        entry = {
            "section_id": args.section,
            "title": title,
            "goal": args.goal or "",
            "evidence_ids": args.evidence_ids if args.evidence_ids is not None else cited,
        }
        outline.append(entry)
    else:
        entry["title"] = title
        if args.goal is not None:
            entry["goal"] = args.goal
        entry["evidence_ids"] = args.evidence_ids if args.evidence_ids is not None else cited

    prev = state.get("sections", {}).get(args.section, {})
    state.setdefault("sections", {})[args.section] = {
        **prev,
        "markdown": markdown + "\n",
        "used_evidence_ids": cited,
        "mode": "dialogue_authored",
        "updated_at": utc_now(),
    }
    sections_dir = paths(root)["sections_dir"]
    sections_dir.mkdir(parents=True, exist_ok=True)
    (sections_dir / f"{args.section}.md").write_text(markdown + "\n", encoding="utf-8")
    state["status"] = "sections_written"
    record_history(state, "import_section", f"导入章节 {args.section}")
    save_state(root, state)

    result = {"section_id": args.section, "cited_evidence_ids": cited, "imported": True}
    exit_code = 0
    if args.verify:
        reps = verify_sections(root, section_id=args.section)
        result["reviews"] = [
            {"section_id": r["section_id"], "ok": r["ok"], "errors": r["error_count"], "warnings": r["warning_count"]}
            for r in reps
        ]
        if reps and not all(r["ok"] for r in reps):
            exit_code = 1
    import json
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
