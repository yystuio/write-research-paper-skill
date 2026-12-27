"""论文写作 Agent 主工作流。所有关键状态落盘，支持断点续跑与人工编辑。"""

from __future__ import annotations

import json
import re
import shutil
import textwrap
import urllib.request
from pathlib import Path
from typing import Any

from .llm import LLMClient
from .state import (
    PROJECT_ROOT,
    ensure_workspace,
    load_state,
    next_code,
    paths,
    read_prompt,
    record_history,
    save_state,
    utc_now,
    write_json,
)
from .tools.pdf_reader import (
    extract_pages,
    extractive_evidence,
    load_pages,
    quote_page_number,
    save_pages,
    strip_reference_section,
)
from .tools.search import (
    SEARCHERS,
    deduplicate_candidates,
    make_citation_key,
    normalize_title,
    to_bibtex,
)
from .tools.verify_citations import (
    EVIDENCE_RE,
    extract_evidence_ids,
    render_report_markdown,
    verify_section,
)


def get_llm(root: Path) -> LLMClient | None:
    # 优先读取项目根目录 .env，其次读取工作区内 .env
    llm = LLMClient.from_env(PROJECT_ROOT / ".env")
    return llm or LLMClient.from_env(root / ".env")


def run_search(
    root: Path,
    queries: list[str],
    sources: list[str],
    limit: int = 10,
) -> dict[str, Any]:
    state = ensure_workspace(root)
    found: list[dict[str, Any]] = []
    errors: list[str] = []
    for query in queries:
        for source in sources:
            if source not in SEARCHERS:
                errors.append(f"未知检索源 {source}")
                continue
            try:
                found.extend(SEARCHERS[source](query, limit=limit))
            except Exception as exc:
                errors.append(f"{source} 检索 '{query}' 失败：{exc}")

    new_unique = deduplicate_candidates(found)
    existing = state.get("candidates", [])
    existing_keys = {
        (c.get("doi") or normalize_title(c.get("title", ""))): True for c in existing
    }
    added: list[dict[str, Any]] = []
    next_candidate_id = len(existing) + 1
    for item in new_unique:
        key = item.get("doi") or normalize_title(item.get("title", ""))
        if key in existing_keys:
            continue
        item["candidate_id"] = f"C{next_candidate_id:03d}"
        next_candidate_id += 1
        existing_keys[key] = True
        existing.append(item)
        added.append(item)

    state["candidates"] = existing
    state["queries"] = sorted(set(state.get("queries", []) + queries))
    state["status"] = "candidates_ready"
    record_history(state, "search", f"新增候选 {len(added)} 篇，来源 {','.join(sources)}")
    save_state(root, state)
    write_json(paths(root)["candidates"], existing)
    return {"added": len(added), "total_candidates": len(existing), "errors": errors}


def select_candidates(root: Path, ids: list[str] | None = None, all_results: bool = False) -> list[str]:
    state = load_state(root)
    candidates = state.get("candidates", [])
    valid_ids = {c["candidate_id"] for c in candidates}
    if all_results:
        selected = sorted(valid_ids)
    else:
        selected = list(dict.fromkeys(ids or []))
        unknown = set(selected) - valid_ids
        if unknown:
            raise ValueError(f"候选编号不存在：{sorted(unknown)}")
    state["selected_ids"] = selected
    state["status"] = "selected"
    record_history(state, "select", f"选中 {len(selected)} 篇候选文献")
    save_state(root, state)
    return selected


ABSTRACT_ONLY_SCOPE = "abstract_only_unverified_fulltext"


def _load_abstract_notes(root: Path) -> dict[str, dict[str, Any]]:
    notes_path = paths(root)["abstract_only_notes"]
    if not notes_path.exists():
        return {}
    try:
        rows = json.loads(notes_path.read_text(encoding="utf-8"))
    except Exception:
        return {}
    if isinstance(rows, dict):
        return {str(k): dict(v) for k, v in rows.items()}
    if isinstance(rows, list):
        return {str(r["candidate_id"]): dict(r) for r in rows if isinstance(r, dict) and r.get("candidate_id")}
    return {}


def _save_abstract_notes(root: Path, notes_map: dict[str, dict[str, Any]]) -> None:
    rows = sorted(notes_map.values(), key=lambda r: str(r.get("candidate_id", "")))
    write_json(paths(root)["abstract_only_notes"], rows)


def _candidate_urls(cand: dict[str, Any]) -> list[str]:
    urls: list[str] = []
    if cand.get("pdf_url"):
        urls.append(str(cand["pdf_url"]))
    if cand.get("arxiv_id"):
        arxiv_url = f"https://arxiv.org/pdf/{cand['arxiv_id']}"
        if arxiv_url not in urls:
            urls.append(arxiv_url)
    return urls


def download_selected(root: Path, ids: list[str] | None = None) -> dict[str, Any]:
    import hashlib

    state = load_state(root)
    target_ids = set(ids or state.get("selected_ids", []))
    downloaded: list[str] = []
    errors: list[str] = []

    manifest_path = paths(root)["download_manifest"]
    manifest: dict[str, Any] = {}
    if manifest_path.exists():
        try:
            raw_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            if isinstance(raw_manifest, dict):
                manifest = raw_manifest
            elif isinstance(raw_manifest, list):
                manifest = {r["candidate_id"]: r for r in raw_manifest if isinstance(r, dict) and r.get("candidate_id")}
        except Exception:
            manifest = {}

    notes_map = _load_abstract_notes(root)
    for cand in state.get("candidates", []):
        cid = cand.get("candidate_id")
        if cid not in target_ids:
            continue
        urls = _candidate_urls(cand)
        record: dict[str, Any] = {
            "candidate_id": cid,
            "source_url": cand.get("url", ""),
            "origin": cand.get("origin") or cand.get("origins"),
            "attempted_urls": urls,
            "status": "failed",
            "local_pdf": None,
            "errors": [],
            "updated_at": utc_now(),
        }
        dest = paths(root)["papers"] / f"{cid}.pdf"
        if not urls:
            msg = f"{cid} 没有公开 PDF 直链，请手动下载后运行 ingest --pdf ..."
            errors.append(msg)
            record["errors"].append(msg)
        else:
            for url in urls:
                try:
                    req = urllib.request.Request(url, headers={"User-Agent": "PaperWritingAgent/0.1"})
                    with urllib.request.urlopen(req, timeout=60) as resp:
                        data = resp.read()
                    if b"%PDF-" not in data[:1024]:
                        raise ValueError("下载内容不是 PDF（可能是出版商落地页，需尝试下一来源或手动下载）")
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                    cand["local_pdf"] = str(dest)
                    downloaded.append(cid)
                    record["status"] = "downloaded"
                    record["local_pdf"] = str(dest)
                    record["downloaded_url"] = url
                    record["sha256"] = hashlib.sha256(data).hexdigest()
                    break
                except Exception as exc:
                    record["errors"].append(f"{url} -> {exc}")
            if record["status"] != "downloaded":
                errors.append(f"{cid} PDF 下载失败：{'; '.join(record['errors'])}")

        if record["status"] == "downloaded":
            notes_map.pop(cid, None)
        else:
            notes_map[cid] = {
                "candidate_id": cid,
                "title": cand.get("title", ""),
                "authors": cand.get("authors") or [],
                "year": cand.get("year"),
                "doi": cand.get("doi", ""),
                "url": cand.get("url", ""),
                "abstract": cand.get("abstract", ""),
                "scope": ABSTRACT_ONLY_SCOPE,
                "reason": "no_public_pdf_url" if not urls else "pdf_download_failed",
                "errors": record["errors"],
                "note": "仅有摘要/元数据线索，未获全文核验；不得进入全文证据池或用作逐字引用来源。",
                "updated_at": record["updated_at"],
            }
        manifest[cid] = record

    write_json(manifest_path, manifest)
    _save_abstract_notes(root, notes_map)
    save_state(root, state)
    return {"downloaded": downloaded, "errors": errors}


def _extract_evidence_with_llm(
    llm: LLMClient, pages: list[str], paper_title: str, max_chars: int = 55000
) -> list[dict[str, Any]]:
    extracted: list[dict[str, Any]] = []
    chunk_parts: list[str] = []
    chunk_len = 0
    chunks: list[str] = []
    for idx, text in enumerate(pages, start=1):
        part = f"\n--- PAGE {idx} ---\n{text}\n"
        if chunk_len + len(part) > max_chars and chunk_parts:
            chunks.append("".join(chunk_parts))
            chunk_parts, chunk_len = [], 0
        chunk_parts.append(part)
        chunk_len += len(part)
    if chunk_parts:
        chunks.append("".join(chunk_parts))

    system = read_prompt("reader.md")
    for chunk in chunks:
        result = llm.chat_json(system, f"文献标题：{paper_title}\n\n原文分页文本：\n{chunk}")
        rows = result.get("evidence", []) if isinstance(result, dict) else result
        if not isinstance(rows, list):
            continue
        for row in rows:
            quote = str(row.get("quote", "")).strip()
            claim = str(row.get("claim", "")).strip()
            if not quote or not claim:
                continue
            real_page = quote_page_number(quote, pages)
            if real_page is None:
                # 程序级丢弃非逐字引文，这是防止“假摘录”的关键闸门
                continue
            extracted.append(
                {
                    "claim": claim,
                    "quote": quote,
                    "page": real_page,
                    "locator": f"{row.get('locator') or '正文'}, p.{real_page}",
                    "origin": "llm_reader",
                }
            )
            if len(extracted) >= 15:
                return extracted
    return extracted


def ingest_pdf(
    root: Path,
    pdf_path: str | Path,
    title: str | None = None,
    authors: list[str] | None = None,
    year: int | None = None,
    doi: str | None = None,
    venue: str | None = None,
    candidate_id: str | None = None,
    is_synthetic_demo: bool = False,
    keywords: list[str] | None = None,
) -> dict[str, Any]:
    state = ensure_workspace(root)
    cand = None
    if candidate_id:
        cand = next(
            (c for c in state.get("candidates", []) if c["candidate_id"] == candidate_id), None
        )
        if cand is None:
            raise ValueError(f"候选编号不存在：{candidate_id}")

    meta = cand or {}
    title = title or meta.get("title") or Path(pdf_path).stem
    authors = authors or meta.get("authors") or []
    year = year or meta.get("year")
    doi = doi if doi is not None else meta.get("doi", "")
    venue = venue or meta.get("venue", "")
    abstract = meta.get("abstract", "")

    # 同一标题 + DOI 不重复入库
    for existing in state.get("papers", {}).values():
        if (doi and existing.get("doi", "").lower() == doi.lower()) or (
            not doi and normalize_title(existing["title"]) == normalize_title(title)
        ):
            return {"paper_id": existing["paper_id"], "already_ingested": True, "evidence_added": 0}

    paper_id = next_code(list(state["papers"].keys()), "P", width=3)
    used_keys = {p["citation_key"] for p in state["papers"].values()}
    citation_key = make_citation_key({"authors": authors, "year": year}, used_keys)

    pages = extract_pages(pdf_path)
    body_pages = strip_reference_section(pages)
    papers_dir = paths(root)["papers"]
    local_pdf = papers_dir / f"{paper_id}.pdf"
    src_pdf = Path(pdf_path).resolve()
    if src_pdf != local_pdf.resolve():
        shutil.copy2(src_pdf, local_pdf)
    # 缓存仅保存参考文献之前的正文页，保持页码索引 1-based 不变
    save_pages(body_pages, papers_dir / f"{paper_id}_pages.json")

    state["papers"][paper_id] = {
        "paper_id": paper_id,
        "citation_key": citation_key,
        "title": title,
        "authors": authors,
        "year": year,
        "doi": doi,
        "venue": venue,
        "url": meta.get("url", f"https://doi.org/{doi}" if doi else ""),
        "abstract": abstract,
        "pdf_path": str(local_pdf),
        "pages_count": len(body_pages),
        "origin": meta.get("origin", "local_pdf"),
        "is_synthetic_demo": is_synthetic_demo,
    }

    # 用户显式传入 --keywords 时完全覆盖默认词表（包括显式传空列表）
    kw_list = keywords if keywords is not None else _topic_keywords(state, title, abstract, root=root)
    llm = get_llm(root)
    if llm is not None:
        try:
            raw_items = _extract_evidence_with_llm(llm, body_pages, title)
        except Exception:
            raw_items = extractive_evidence(body_pages, kw_list, limit=12)
    else:
        raw_items = extractive_evidence(body_pages, kw_list, limit=12)

    added_items = _append_evidence(state, paper_id, raw_items)
    # 成功导入全文后，将该文献从 abstract_only 线索清单移除
    notes_map = _load_abstract_notes(root)
    changed_notes = False
    for cid_key, note_row in list(notes_map.items()):
        if (candidate_id and cid_key == candidate_id) or (
            doi and note_row.get("doi", "").lower() == doi.lower()
        ):
            notes_map.pop(cid_key, None)
            changed_notes = True
    if changed_notes:
        _save_abstract_notes(root, notes_map)
    state["status"] = "evidence_ready"
    record_history(state, "ingest", f"{paper_id}《{title}》提取 {len(added_items)} 条证据")
    save_state(root, state)
    write_json(paths(root)["evidence_dir"] / f"{paper_id}.json", added_items)
    return {
        "paper_id": paper_id,
        "citation_key": citation_key,
        "pages": len(pages),
        "evidence_added": len(added_items),
        "mode": "llm_reader" if llm is not None else "extractive_offline",
    }


DOMAIN_KEYWORDS = [
    "溶解无机碳", "溶解有机碳", "颗粒有机碳", "无机碳", "有机碳", "碳通量", "入海通量",
    "碳循环", "碳酸盐", "总碱度", "河口", "入海河流", "河流", "海河口", "海河",
    "永定新河", "独流减河", "渤海湾", "渤海", "盐度", "潮汐", "潮周期", "防潮闸",
    "低氧", "溶解氧", "缺氧", "悬浮物", "再悬浮", "沉降", "埋藏", "人类活动",
    "富营养化", "污水", "养殖", "湿地", "碳汇", "源汇",
    "lateral carbon", "carbon flux", "dissolved inorganic carbon", "dissolved organic carbon",
    "particulate organic carbon", "DIC", "DOC", "POC", "alkalinity", "salinity", "tidal",
    "tide", "estuary", "estuarine", "riverine", "hypoxia", "oxygen", "residence time",
    "sluice", "outwelling", "groundwater", "resuspension", "Bohai", "anthropogenic",
    "wastewater", "runoff", "discharge", "export", "budget",
]


def _topic_keywords(
    state: dict[str, Any], extra: str = "", abstract: str = "", root: Path | None = None
) -> list[str]:
    # 工作区放置 domain_keywords.json（字符串数组）可整体替换内置词表，无需改源码
    kw_file = paths(root)["domain_keywords"] if root is not None else None
    domain_words = DOMAIN_KEYWORDS
    if kw_file is not None and kw_file.exists():
        try:
            custom = json.loads(kw_file.read_text(encoding="utf-8"))
            if isinstance(custom, list) and all(isinstance(x, str) for x in custom):
                domain_words = custom
        except Exception:
            pass
    text = f"{state.get('topic', '')} {extra} {abstract}"
    lower_text = text.lower()
    matched = [k for k in domain_words if k.lower() in lower_text]
    generic = [w.lower() for w in re.findall(r"[A-Za-z][A-Za-z-]{4,}", text.lower())]
    words = list(dict.fromkeys(matched + generic))
    return words[:35]


def _append_evidence(state: dict[str, Any], paper_id: str, items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    pages_file = paths_from_state_papers(state, paper_id)
    pages = load_pages(pages_file) if pages_file and pages_file.exists() else None
    if pages is not None:
        pages = strip_reference_section(pages)
    existing_ids = [e["evidence_id"] for e in state.get("evidence", [])]
    existing_quotes = {e["quote"] for e in state["evidence"]}
    added = []
    for item in items:
        quote = str(item.get("quote", "")).strip()
        claim = str(item.get("claim", "")).strip()
        if not quote or not claim or quote in existing_quotes:
            continue
        real_page = quote_page_number(quote, pages) if pages is not None else None
        if pages is not None and real_page is None:
            continue
        eid = next_code(existing_ids + [a["evidence_id"] for a in added], "E", width=4)
        row = {
            "evidence_id": eid,
            "paper_id": paper_id,
            "claim": claim,
            "quote": quote,
            # 始终以程序定位的真实页码为准，忽略外部手填的 page，避免错页污染
            "page": int(real_page) if real_page is not None else 0,
            "locator": item.get("locator") or f"p.{real_page or '?'}",
            "origin": item.get("origin", "manual"),
        }
        added.append(row)
        existing_quotes.add(quote)
    state.setdefault("evidence", []).extend(added)
    return added


def paths_from_state_papers(state: dict[str, Any], paper_id: str) -> Path | None:
    paper = state.get("papers", {}).get(paper_id)
    if not paper:
        return None
    pdf_path = Path(paper["pdf_path"])
    return pdf_path.with_name(f"{paper_id}_pages.json")


def add_manual_evidence(root: Path, items: list[dict[str, Any]]) -> dict[str, Any]:
    state = load_state(root)
    by_paper: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        pid = item["paper_id"]
        if pid not in state.get("papers", {}):
            raise ValueError(f"paper_id 不存在：{pid}")
        by_paper.setdefault(pid, []).append(item)
    added_all: list[dict[str, Any]] = []
    for pid, rows in by_paper.items():
        added = _append_evidence(state, pid, rows)
        added_all.extend(added)
        write_json(paths(root)["evidence_dir"] / f"{pid}.json", [
            e for e in state["evidence"] if e["paper_id"] == pid
        ])
    record_history(state, "add_evidence", f"手工补充 {len(added_all)} 条证据")
    save_state(root, state)
    return {"added": len(added_all), "evidence_ids": [e["evidence_id"] for e in added_all]}


def build_outline(root: Path, paper_type: str | None = None, language: str | None = None) -> list[dict[str, Any]]:
    state = load_state(root)
    if paper_type:
        state["paper_type"] = paper_type
    if language:
        state["language"] = language
    if not state.get("evidence"):
        raise ValueError("证据库为空，请先 ingest PDF 或 add-evidence")

    evidence_compact = [
        {
            "evidence_id": e["evidence_id"],
            "paper_id": e["paper_id"],
            "title": state["papers"][e["paper_id"]]["title"],
            "claim": e["claim"],
        }
        for e in state["evidence"]
    ]
    valid_eids = {e["evidence_id"] for e in evidence_compact}
    llm = get_llm(root)
    sections: list[dict[str, Any]] = []

    if llm is not None:
        user_payload = json.dumps(
            {
                "topic": state["topic"],
                "paper_type": state["paper_type"],
                "language": state["language"],
                "existing_research_questions": state.get("research_questions", []),
                "evidence_cards": evidence_compact,
            },
            ensure_ascii=False,
        )
        result = llm.chat_json(read_prompt("planner.md"), user_payload)
        state["research_questions"] = result.get("research_questions", state.get("research_questions", []))
        for idx, sec in enumerate(result.get("sections", []), start=1):
            eids = [x for x in sec.get("evidence_ids", []) if x in valid_eids]
            sections.append(
                {
                    "section_id": f"S{idx}",
                    "title": sec.get("title") or f"第 {idx} 节",
                    "goal": sec.get("goal") or "",
                    "evidence_ids": eids,
                }
            )
        state["outline_mode"] = "llm_planner"
    else:
        is_zh = state.get("language", "zh").startswith("zh")
        titles = (
            ["引言与问题提出", "证据综述与研究现状", "综合讨论：机制、边界与局限", "结论与未来工作"]
            if is_zh
            else ["Introduction", "Evidence Review", "Discussion and Limitations", "Conclusion"]
        )
        buckets: list[list[str]] = [[] for _ in titles]
        for idx, item in enumerate(evidence_compact):
            buckets[idx % len(titles)].append(item["evidence_id"])
        goals_zh = [
            "界定研究问题、范围与写作目标；只用证据支撑背景判断。",
            "按主题梳理证据卡片中的主要结论，指出共识与差异。",
            "比较证据之间的张力、方法边界与潜在混杂因素，避免过度外推。",
            "总结现有证据能支持的结论与尚待补充的证据缺口。",
        ]
        goals_en = [
            "Define scope and research problem using only cited evidence.",
            "Synthesize findings and agreements/disagreements across sources.",
            "Discuss boundaries, limitations and alternative explanations.",
            "Summarize supported conclusions and remaining evidence gaps.",
        ]
        sections = [
            {
                "section_id": f"S{i + 1}",
                "title": titles[i],
                "goal": (goals_zh if is_zh else goals_en)[i],
                "evidence_ids": buckets[i],
            }
            for i in range(len(titles))
        ]
        state["outline_mode"] = "template_offline"

    state["outline"] = sections
    state["status"] = "outline_ready"
    record_history(state, "outline", f"生成 {len(sections)} 个章节，模式 {state['outline_mode']}")
    save_state(root, state)
    return sections


def write_sections(root: Path, section_id: str | None = None) -> list[str]:
    state = load_state(root)
    outline = state.get("outline", [])
    if not outline:
        raise ValueError("提纲为空，请先运行 outline")

    targets = [s for s in outline if section_id is None or s["section_id"] == section_id]
    if section_id and not targets:
        raise ValueError(f"章节不存在：{section_id}")

    evidence_map = {e["evidence_id"]: e for e in state["evidence"]}
    llm = get_llm(root)
    written: list[str] = []
    sections_dir = paths(root)["sections_dir"]

    for sec in targets:
        allowed = []
        for eid in sec["evidence_ids"]:
            ev = evidence_map[eid]
            paper = state["papers"][ev["paper_id"]]
            allowed.append({**ev, "citation_key": paper["citation_key"], "paper_title": paper["title"]})

        if llm is not None:
            user_payload = json.dumps(
                {
                    "paper_topic": state["topic"],
                    "paper_type": state["paper_type"],
                    "language": state["language"],
                    "research_questions": state.get("research_questions", []),
                    "section": sec,
                    "allowed_evidence": allowed,
                    "other_section_titles": [s["title"] for s in outline if s["section_id"] != sec["section_id"]],
                },
                ensure_ascii=False,
            )
            result = llm.chat_json(read_prompt("writer.md"), user_payload)
            markdown = result.get("markdown", "").strip()
            gaps = result.get("gaps", [])
            mode = "llm_writer"
        else:
            is_zh = state.get("language", "zh").startswith("zh")
            lines = [f"## {sec['title']}", ""]
            if is_zh:
                lines.append(
                    "> 离线组装草稿：以下句子直接取自证据卡片，未做跨文献推理改写。配置 LLM 后本节点会生成综合论述。"
                )
                lines.append("")
                for item in allowed:
                    lines.append(
                        f"《{item['paper_title']}》的相关证据指出：{item['claim']}[{item['evidence_id']}]"
                    )
                    lines.append("")
                gaps = [] if allowed else ["本节尚无分配的证据，需补充检索或手工录入证据。"]
            else:
                lines.append(
                    "> Offline assembled draft: sentences below are grounded in evidence cards. Configure an LLM for synthesis."
                )
                lines.append("")
                for item in allowed:
                    lines.append(
                        f"According to the evidence in \"{item['paper_title']}\": {item['claim']} [{item['evidence_id']}]"
                    )
                    lines.append("")
                gaps = [] if allowed else ["No evidence assigned to this section."]
            markdown = "\n".join(lines).strip()
            mode = "offline_assembly"

        if gaps:
            markdown += "\n\n### 证据缺口（GAP）\n\n" + "\n".join(f"- {g}" for g in gaps) + "\n"

        state.setdefault("sections", {})[sec["section_id"]] = {
            "markdown": markdown + "\n",
            "used_evidence_ids": extract_evidence_ids(markdown),
            "gaps": gaps,
            "mode": mode,
            "updated_at": utc_now(),
        }
        (sections_dir / f"{sec['section_id']}.md").write_text(markdown + "\n", encoding="utf-8")
        written.append(sec["section_id"])

    state["status"] = "sections_written"
    record_history(state, "write", f"写作章节：{', '.join(written)}")
    save_state(root, state)
    return written


def verify_sections(
    root: Path,
    section_id: str | None = None,
    check_doi: bool = False,
    use_llm: bool = False,
) -> list[dict[str, Any]]:
    state = load_state(root)
    section_ids = [s["section_id"] for s in state.get("outline", [])]
    for extra in state.get("sections", {}):
        if extra not in section_ids:
            section_ids.append(extra)
    if section_id:
        section_ids = [s for s in section_ids if s == section_id]
        if not section_ids:
            raise ValueError(f"章节不存在或未写作：{section_id}")

    llm = get_llm(root) if use_llm else None
    evidence_map = {e["evidence_id"]: e for e in state["evidence"]}
    reports = []
    for sid in section_ids:
        if sid not in state.get("sections", {}):
            continue
        rep = verify_section(state, sid, root, check_doi=check_doi)
        if llm is not None and rep["ok"]:
            markdown = state["sections"][sid]["markdown"]
            cited_cards = [evidence_map[eid] for eid in rep["cited_evidence_ids"] if eid in evidence_map]
            payload = json.dumps(
                {"section_markdown": markdown, "cited_evidence": cited_cards}, ensure_ascii=False
            )
            try:
                rep["llm_review"] = llm.chat_json(read_prompt("verifier.md"), payload)
            except Exception as exc:
                rep["llm_review"] = {"summary": f"模型审稿未完成：{exc}", "issues": []}
        state.setdefault("reviews", {})[sid] = rep
        write_json(paths(root)["reviews_dir"] / f"{sid}.json", rep)
        reports.append(rep)

    record_history(state, "verify", f"核验 {len(reports)} 节")
    save_state(root, state)
    (paths(root)["reviews_dir"] / "report.md").write_text(
        render_report_markdown(reports), encoding="utf-8"
    )
    return reports


def revise_section(root: Path, section_id: str) -> bool:
    """依据最近一次核验报告修改单节；离线模式不自动改写，避免掩盖问题。"""
    state = load_state(root)
    rep = state.get("reviews", {}).get(section_id)
    sec_state = state.get("sections", {}).get(section_id)
    if not rep or not sec_state:
        raise ValueError("请先对目标章节运行 verify")
    llm = get_llm(root)
    if llm is None:
        raise RuntimeError("离线模式不自动重写审稿意见；请配置 LLM 后运行 revise，或手工编辑 sections/*.md 后重新 verify")

    outline_sec = next(s for s in state["outline"] if s["section_id"] == section_id)
    evidence_map = {e["evidence_id"]: e for e in state["evidence"]}
    allowed = [evidence_map[eid] for eid in outline_sec["evidence_ids"] if eid in evidence_map]
    user_payload = json.dumps(
        {
            "section": outline_sec,
            "previous_draft": sec_state["markdown"],
            "review_report": rep,
            "allowed_evidence": allowed,
            "instruction": "逐条修复 review_report 中的问题；只使用 allowed_evidence；输出 writer 约定的 JSON。",
        },
        ensure_ascii=False,
    )
    result = llm.chat_json(read_prompt("writer.md"), user_payload)
    markdown = result["markdown"]
    state["sections"][section_id] = {
        **sec_state,
        "markdown": markdown + "\n",
        "used_evidence_ids": extract_evidence_ids(markdown),
        "updated_at": utc_now(),
    }
    (paths(root)["sections_dir"] / f"{section_id}.md").write_text(markdown + "\n", encoding="utf-8")
    save_state(root, state)
    verify_sections(root, section_id=section_id)
    return True


def _format_reference_line(number: int, paper: dict[str, Any]) -> str:
    authors = paper.get("authors") or []
    if authors:
        has_cjk = any(any("\u4e00" <= ch <= "\u9fff" for ch in a) for a in authors[:3])
        suffix = (" 等" if has_cjk else " et al") if len(authors) > 3 else ""
        author_str = ", ".join(authors[:3]) + suffix
    else:
        author_str = "佚名"
    year = paper.get("year") or "n.d."
    parts = [f"[{number}] {author_str}. {paper['title']}[J/OL]."]
    if paper.get("venue"):
        parts.append(f"{paper['venue']}, {year}.")
    else:
        parts.append(f"{year}.")
    if paper.get("doi"):
        parts.append(f"DOI: {paper['doi']}.")
    elif paper.get("url"):
        parts.append(f"{paper['url']}.")
    return " ".join(parts)


def _merge_numeric_citations(match: re.Match[str]) -> str:
    """将相邻的 [n][m] 引用合并为去重升序的 [n,m] 或 [n-m] 形式（不跨行合并）。"""
    nums = sorted({int(n) for n in re.findall(r"\d+", match.group(0))})
    if not nums:
        return match.group(0)
    ranges: list[str] = []
    start = prev = nums[0]
    for n in nums[1:]:
        if n == prev + 1:
            prev = n
            continue
        ranges.append(f"{start}-{prev}" if prev > start else f"{start}")
        start = prev = n
    ranges.append(f"{start}-{prev}" if prev > start else f"{start}")
    return "[" + ",".join(ranges) + "]"


def _content_sha256(text: str) -> str:
    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def export_outputs(root: Path, require_doi_check: bool = False) -> dict[str, str]:
    state = load_state(root)
    section_ids: list[str] = []
    for s in state.get("outline", []):
        sid = s["section_id"]
        if sid in state.get("sections", {}) and sid not in section_ids:
            section_ids.append(sid)
    for sid in sorted(state.get("sections", {})):
        if sid not in section_ids:
            section_ids.append(sid)

    number_map: dict[str, int] = {}  # paper_id -> 参考文献序号
    ordered_pids: list[str] = []
    evidence_map = {e["evidence_id"]: e for e in state["evidence"]}
    unknown_markers: set[str] = set()

    def replace_marker(match: re.Match[str]) -> str:
        eid = match.group(1)
        ev = evidence_map.get(eid)
        if not ev:
            unknown_markers.add(eid)
            return f"[未核验证据 {eid}]"
        pid = ev["paper_id"]
        if pid not in number_map:
            number_map[pid] = len(ordered_pids) + 1
            ordered_pids.append(pid)
        return f"[{number_map[pid]}]"

    rendered_sections: list[str] = []
    for sid in section_ids:
        sec = state.get("sections", {}).get(sid)
        if not sec:
            continue
        text = EVIDENCE_RE.sub(replace_marker, sec["markdown"])
        text = re.sub(r"(?:\[\d+\][ \t]*){2,}", _merge_numeric_citations, text)
        rendered_sections.append(text.strip() + "\n")

    reviews_map = state.get("reviews", {}) or {}
    reviews = [reviews_map[sid] for sid in section_ids if sid in reviews_map]
    missing_written = [
        s["section_id"] for s in state.get("outline", []) if s["section_id"] not in section_ids
    ]
    stale_or_missing: list[str] = []
    for sid in section_ids:
        rep = reviews_map.get(sid)
        md_now = state["sections"][sid].get("markdown", "")
        if (
            not rep
            or not rep.get("ok", False)
            or rep.get("content_sha256") != _content_sha256(md_now)
            or (require_doi_check and not rep.get("check_doi", False))
        ):
            stale_or_missing.append(sid)

    has_error = (not section_ids) or bool(stale_or_missing) or bool(unknown_markers) or bool(missing_written)
    body_parts: list[str] = []
    title = state.get("topic") or "未命名论文"
    if has_error:
        detail = []
        if stale_or_missing:
            detail.append("未核验/核验未通过/核验后已修改或缺 DOI 核验章节：" + ", ".join(stale_or_missing))
        if missing_written:
            detail.append("提纲中尚未写作的章节：" + ", ".join(missing_written))
        if unknown_markers:
            detail.append("不存在的证据标记：" + ", ".join(sorted(unknown_markers)))
        suffix = f"（{'；'.join(detail)}）" if detail else ""
        body_parts.append(
            f"> **注意**：存在尚未核验或核验未通过的章节{suffix}。本稿为工作草稿，请勿直接投稿。\n"
        )
    body_parts.append(f"# {title}\n")
    body_parts.extend(rendered_sections)

    # 同一篇论文的多条证据共用一个参考文献序号；BibTeX 同样按论文去重
    cited_papers = [state["papers"][pid] for pid in ordered_pids if pid in state["papers"]]
    ref_lines = [
        _format_reference_line(number_map[paper["paper_id"]], paper)
        for paper in cited_papers
    ]
    if ref_lines:
        body_parts.append("## 参考文献\n\n" + "\n\n".join(ref_lines) + "\n")
    out = paths(root)["output"]
    out.mkdir(parents=True, exist_ok=True)
    paper_md = out / "paper.md"
    bib_path = out / "references.bib"
    report_path = out / "verification_report.md"
    paper_md.write_text("\n".join(body_parts), encoding="utf-8")
    bib_path.write_text("\n\n".join(to_bibtex(p) for p in cited_papers) + ("\n" if cited_papers else ""), encoding="utf-8")
    report_md = render_report_markdown(reviews) if reviews else "# 尚未运行 verify\n"
    report_path.write_text(report_md, encoding="utf-8")
    status = "exported_draft" if has_error else "exported_verified_draft"
    state["status"] = status
    record_history(state, "export", str(paper_md))
    save_state(root, state)
    return {
        "paper_md": str(paper_md),
        "references_bib": str(bib_path),
        "report": str(report_path),
        "status": status,
    }


def run_demo(root: Path) -> dict[str, Any]:
    """完全离线的端到端演示：生成明确标注的合成 PDF，走完整证据核验链路。"""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    ensure_workspace(root, topic="基于证据的大语言模型学术写作工作流")
    # 清理由 demo 自己重复运行时可能残留的引用状态，保留目录干净
    state = load_state(root)
    state.update({"papers": {}, "evidence": [], "outline": [], "sections": {}, "reviews": {}})
    save_state(root, state)

    demo_sources = [
        {
            "title": "Synthetic Demo Paper A: Evidence Grounding in Academic Drafting",
            "filename": "demo_source_a.pdf",
            "sentences": [
                "This is a synthetic demonstration document created only to test the paper agent pipeline.",
                "Evidence grounding requires every citation claim to map to a verbatim passage in the source document.",
                "Our synthetic workflow stores a quote locator and page number alongside each evidence card.",
                "In this toy example, separating retrieval from drafting reduces unsupported statements in the draft.",
                "A citation verifier checks whether quoted strings can be located in the extracted PDF text.",
                "Limitations include small corpus size and the absence of human domain review in this demonstration.",
            ],
        },
        {
            "title": "Synthetic Demo Paper B: Limits of Automated Literature Review",
            "filename": "demo_source_b.pdf",
            "sentences": [
                "This second synthetic source illustrates limitations of automated literature review pipelines.",
                "Language models can generate plausible but nonexistent references when retrieval is not constrained.",
                "Human confirmation remains important when selecting research questions and accepting novelty claims.",
                "Automated checks can flag unmatched numbers and causal wording that exceeds the cited passage.",
                "The benchmark shows how provenance metadata improves auditability of machine generated drafts.",
                "Future work should evaluate citation support with blinded expert reviewers across scientific fields.",
            ],
        },
    ]

    demo_dir = root / "demo_sources"
    demo_dir.mkdir(parents=True, exist_ok=True)
    ingest_results = []
    for item in demo_sources:
        pdf_path = demo_dir / item["filename"]
        c = canvas.Canvas(str(pdf_path), pagesize=A4)
        width, height = A4
        # 第 1 页：标题与前 3 句；第 2 页：后 3 句，保证跨页定位也被测试
        for page_sentences in (item["sentences"][:3], item["sentences"][3:]):
            y = height - 60
            c.setFont("Helvetica-Bold", 13)
            for line in textwrap.wrap(item["title"], 70):
                c.drawString(50, y, line)
                y -= 20
            c.setFont("Helvetica", 11)
            y -= 20
            for sentence in page_sentences:
                for line in textwrap.wrap(sentence, 85):
                    c.drawString(50, y, line)
                    y -= 18
                y -= 12
            c.showPage()
        c.save()
        ingest_results.append(
            ingest_pdf(
                root,
                pdf_path,
                title=item["title"],
                authors=["Demo Research Group"],
                year=2025,
                is_synthetic_demo=True,
            )
        )

    build_outline(root)
    write_sections(root)
    reports = verify_sections(root)
    exported = export_outputs(root)
    return {
        "workspace": str(root.resolve()),
        "ingest": ingest_results,
        "sections": len(load_state(root)["sections"]),
        "all_verified_ok": all(r["ok"] for r in reports) and len(reports) > 0,
        "exports": exported,
        "note": "演示文献为程序生成的合成测试材料（非真实论文），仅用于验证流程与引用核验。",
    }
