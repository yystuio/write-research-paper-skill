"""程序级引用核验：证据存在性、允许引用范围、逐字引文定位、数字与因果风险。"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path
from typing import Any

from .pdf_reader import load_pages, quote_page_number, strip_reference_section
from .search import verify_doi_crossref

EVIDENCE_RE = re.compile(r"(?<![A-Za-z0-9])\[?(E\d{4,})\]?")


def extract_evidence_ids(markdown: str) -> list[str]:
    seen: list[str] = []
    for item in EVIDENCE_RE.findall(markdown or ""):
        if item not in seen:
            seen.append(item)
    return seen


def _issue(code: str, message: str, severity: str = "warning", evidence_id: str | None = None) -> dict[str, Any]:
    row: dict[str, Any] = {"code": code, "severity": severity, "message": message}
    if evidence_id:
        row["evidence_id"] = evidence_id
    return row


def verify_section(
    state: dict[str, Any],
    section_id: str,
    workspace_root: Path,
    check_doi: bool = False,
) -> dict[str, Any]:
    section = state.get("sections", {}).get(section_id)
    issues: list[dict[str, Any]] = []
    markdown = (section or {}).get("markdown", "")
    content_sha256 = hashlib.sha256(markdown.encode("utf-8")).hexdigest() if markdown else None
    if not section or not markdown.strip():
        return {
            "section_id": section_id,
            "ok": False,
            "cited_evidence_ids": [],
            "issues": [_issue("empty_section", "章节不存在或正文为空", "error")],
            "llm_review": None,
            "check_doi": check_doi,
            "content_sha256": content_sha256,
            "error_count": 1,
            "warning_count": 0,
            "doi_checks": {},
        }
    cited_ids = extract_evidence_ids(markdown)
    evidence_map = {e["evidence_id"]: e for e in state.get("evidence", [])}
    outline_entry = next(
        (s for s in state.get("outline", []) if s.get("section_id") == section_id), None
    )
    allowed_ids = set(outline_entry.get("evidence_ids", [])) if outline_entry else set()

    outline_title = str(outline_entry.get("title", "")) if outline_entry else ""
    title_lower = outline_title.lower()
    is_self_contained_section = any(k in outline_title for k in ("结果", "摘要", "结论")) or any(
        k in title_lower for k in ("results", "abstract", "conclusion")
    )
    if not cited_ids and not is_self_contained_section:
        issues.append(_issue("no_citations", "本节没有任何 [E....] 证据标记"))

    pages_cache: dict[str, list[str] | None] = {}
    doi_results: dict[str, dict[str, Any]] = {}

    for eid in cited_ids:
        ev = evidence_map.get(eid)
        if not ev:
            issues.append(_issue("unknown_evidence", f"引用了不存在的证据 {eid}", "error", eid))
            continue

        if allowed_ids and eid not in allowed_ids:
            issues.append(
                _issue("outside_outline_evidence", f"{eid} 不在本节提纲允许的证据列表中", "warning", eid)
            )

        paper_id = ev.get("paper_id")
        paper = state.get("papers", {}).get(paper_id)
        if not paper:
            issues.append(_issue("missing_paper", f"{eid} 对应的文献 {paper_id} 不存在", "error", eid))
            continue

        pages_path = workspace_root / "papers" / f"{paper_id}_pages.json"
        if paper_id not in pages_cache:
            pages_cache[paper_id] = load_pages(pages_path) if pages_path.exists() else None
        pages = pages_cache[paper_id]
        if pages is not None:
            # 双重保险：即使旧工作区缓存包含参考文献页，也在核验前截断，页码索引不变
            pages = strip_reference_section(pages)
            pages_cache[paper_id] = pages
            found_page = quote_page_number(ev.get("quote", ""), pages)
            if found_page is None:
                issues.append(
                    _issue("quote_not_found", f"{eid} 的 quote 未能在 PDF 正文（参考文献之前）中逐字定位", "error", eid)
                )
            elif ev.get("page") and found_page != int(ev["page"]):
                issues.append(
                    _issue(
                        "page_mismatch",
                        f"{eid} 记录页码 p.{ev['page']}，实际位于 p.{found_page}",
                        "warning",
                        eid,
                    )
                )
        else:
            issues.append(
                _issue("quote_source_missing", f"{eid} 无本地 PDF 页文本，无法自动核对原文", "warning", eid)
            )

        if check_doi:
            doi = paper.get("doi", "")
            cache_key = doi or f"nodoi:{paper_id}"
            if cache_key not in doi_results:
                if doi:
                    result = verify_doi_crossref(doi, paper.get("title", ""))
                    doi_results[cache_key] = result
                    if result["ok"] is False:
                        issues.append(_issue("doi_mismatch", f"{paper_id}: {result['message']}", "error", eid))
                    elif result["ok"] is None:
                        issues.append(_issue("doi_check_unavailable", f"{paper_id}: {result['message']}", "warning", eid))
                else:
                    doi_results[cache_key] = {"ok": None, "message": "无 DOI（预印本或本地文献属正常情况）"}
                    issues.append(
                        _issue("doi_missing", f"{paper_id} 无 DOI，未做 Crossref 在线核验", "warning", eid)
                    )

        # 强因果措辞与具体证据原文比对
        for para in [p for p in re.split(r"\n+", markdown) if p.strip()]:
            para_eids = extract_evidence_ids(para)
            if eid not in para_eids:
                continue
            cleaned = EVIDENCE_RE.sub("", para)
            quote_norm = (ev.get("quote", "") + " " + ev.get("claim", "")).lower()
            strong_causal = ("证明" in cleaned or "导致" in cleaned or "proves" in cleaned.lower())
            quote_has_causal = any(w in quote_norm for w in ("证明", "导致", "caus", "prove", "demonstrat"))
            if strong_causal and not quote_has_causal:
                issues.append(
                    _issue("possible_causal_overclaim", f"{eid} 使用了强因果措辞，但证据原文未必支持，请核对", "warning", eid)
                )

    # 数字核验按段落汇总该段全部引用证据的数字合集，避免多证据同段时互相误报；同一数字每段只报一次
    for para in [p for p in re.split(r"\n+", markdown) if p.strip()]:
        para_eids = [eid for eid in extract_evidence_ids(para) if eid in evidence_map]
        if not para_eids:
            continue
        allowed_numbers: set[str] = set()
        for para_eid in para_eids:
            ev_item = evidence_map[para_eid]
            text_norm = (ev_item.get("quote", "") + " " + ev_item.get("claim", "")).lower()
            allowed_numbers.update(re.findall(r"\d+(?:\.\d+)?%?", text_norm))
        cleaned = EVIDENCE_RE.sub("", para)
        reported: set[str] = set()
        for num in re.findall(r"\d+(?:\.\d+)?%?", cleaned):
            numeric = float(num.rstrip("%"))
            if (num.endswith("%") or "." in num or numeric >= 10) and num not in allowed_numbers and num not in reported:
                reported.add(num)
                issues.append(
                    _issue(
                        "unmatched_number",
                        f"段落引用证据（{', '.join(para_eids)}）原文均未包含数字 {num}，请核实",
                        "warning",
                        para_eids[0],
                    )
                )

    errors = [i for i in issues if i["severity"] == "error"]
    return {
        "section_id": section_id,
        "ok": len(errors) == 0,
        "cited_evidence_ids": cited_ids,
        "issues": issues,
        "error_count": len(errors),
        "warning_count": sum(1 for i in issues if i["severity"] == "warning"),
        "doi_checks": doi_results,
        "llm_review": None,
        "check_doi": check_doi,
        "content_sha256": content_sha256,
    }


def render_report_markdown(reports: list[dict[str, Any]]) -> str:
    lines = ["# 引用与论断核验报告", ""]
    if not reports:
        lines.append("尚未运行核验。")
        return "\n".join(lines) + "\n"

    for rep in reports:
        status = "通过（无程序级错误）" if rep["ok"] else "未通过（存在必须修复的错误）"
        lines.append(f"## {rep['section_id']} — {status}")
        lines.append("")
        lines.append(f"- 引用证据：{', '.join(rep['cited_evidence_ids']) or '无'}")
        lines.append(f"- 错误：{rep.get('error_count', 0)}；警告：{rep.get('warning_count', 0)}")
        lines.append("")
        for issue in rep["issues"]:
            icon = "ERROR" if issue["severity"] == "error" else "WARN"
            lines.append(f"- [{icon}] `{issue['code']}`：{issue['message']}")
        llm_review = rep.get("llm_review")
        if llm_review:
            lines.append("")
            lines.append("### 独立模型审稿意见")
            lines.append("")
            if isinstance(llm_review, dict):
                for item in llm_review.get("issues", []):
                    lines.append(f"- [{item.get('severity', 'warning')}] {item.get('problem', '')}（建议：{item.get('suggestion', '')}）")
                if llm_review.get("summary"):
                    lines.append(f"\n总结：{llm_review['summary']}")
            else:
                lines.append(str(llm_review))
        lines.append("")
    return "\n".join(lines)
