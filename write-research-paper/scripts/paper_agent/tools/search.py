"""真实文献检索（OpenAlex / Crossref / arXiv）与 DOI 核验、BibTeX 生成。"""

from __future__ import annotations

import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from difflib import SequenceMatcher
from typing import Any

USER_AGENT = "PaperWritingAgent/0.1 (https://localhost; academic-writing-assistant)"


class HttpStatusError(RuntimeError):
    """带 HTTP 状态码的请求异常，供上层区分 404 与限流/网络故障。"""

    def __init__(self, code: int, url: str):
        self.code = code
        self.url = url
        super().__init__(f"请求失败 HTTP {code}: {url}")


def _request_text(url: str, timeout: int = 25, retries: int = 2) -> str:
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read().decode("utf-8", errors="replace")
        except urllib.error.HTTPError as exc:
            last_error = exc
            # 铁律：遇到 429 立即停止，绝不重试；404 等客户端错误也不重试
            if exc.code == 429:
                raise HttpStatusError(429, url) from exc
            if exc.code not in (500, 502, 503, 504) or attempt == retries:
                raise HttpStatusError(exc.code, url) from exc
            retry_after = exc.headers.get("Retry-After")
            delay = float(retry_after) if retry_after and retry_after.isdigit() else 2.0 * (attempt + 1)
            time.sleep(min(delay, 10))
        except urllib.error.URLError as exc:
            last_error = exc
            if attempt == retries:
                raise RuntimeError(f"网络请求失败 {url}: {exc.reason}") from exc
            time.sleep(2.0 * (attempt + 1))
    raise RuntimeError(f"请求失败: {last_error}")


def _strip_tags(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text or "").strip()


def _norm_doi(doi: str | None) -> str:
    if not doi:
        return ""
    doi = doi.strip().lower()
    for prefix in ("https://doi.org/", "http://doi.org/", "doi:"):
        if doi.startswith(prefix):
            doi = doi[len(prefix):]
    return doi


def normalize_title(title: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (title or "").lower())


def _openalex_abstract(index: dict[str, list[int]] | None) -> str:
    if not index:
        return ""
    positions: dict[int, str] = {}
    for word, positions_list in index.items():
        for pos in positions_list:
            positions[pos] = word
    return " ".join(positions[k] for k in sorted(positions))


def search_openalex(query: str, limit: int = 10) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"search": query, "per-page": min(max(limit, 1), 50)})
    import json

    data = json.loads(_request_text(f"https://api.openalex.org/works?{params}"))
    items = []
    for work in data.get("results", [])[:limit]:
        authors = [
            a.get("author", {}).get("display_name", "")
            for a in work.get("authorships", [])
            if a.get("author", {}).get("display_name")
        ]
        source = (work.get("primary_location") or {}).get("source") or {}
        pdf_url = ((work.get("open_access") or {}).get("oa_url")) or ""
        items.append(
            {
                "title": work.get("title") or "",
                "authors": authors,
                "year": work.get("publication_year"),
                "doi": _norm_doi(work.get("doi")),
                "venue": source.get("display_name") or "",
                "abstract": _openalex_abstract(work.get("abstract_inverted_index")),
                "url": work.get("doi") or work.get("id") or "",
                "pdf_url": pdf_url if pdf_url.lower().endswith(".pdf") else "",
                "arxiv_id": "",
                "origin": "openalex",
            }
        )
    return items


def search_crossref(query: str, limit: int = 10) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode({"query.bibliographic": query, "rows": min(max(limit, 1), 50)})
    import json

    data = json.loads(_request_text(f"https://api.crossref.org/works?{params}"))
    items = []
    for work in data.get("message", {}).get("items", [])[:limit]:
        authors = []
        for a in work.get("author", []):
            name = " ".join(x for x in [a.get("given", ""), a.get("family", "")] if x).strip()
            if name:
                authors.append(name)
        parts = (work.get("issued") or {}).get("date-parts") or [[None]]
        year = parts[0][0] if parts and parts[0] else None
        link_pdfs = [
            lnk.get("URL", "")
            for lnk in work.get("link", [])
            if str(lnk.get("content-type", "")).lower() == "application/pdf"
        ]
        items.append(
            {
                "title": (work.get("title") or [""])[0],
                "authors": authors,
                "year": year,
                "doi": _norm_doi(work.get("DOI")),
                "venue": (work.get("container-title") or [""])[0],
                "abstract": _strip_tags(work.get("abstract", "")),
                "url": work.get("URL") or "",
                "pdf_url": link_pdfs[0] if link_pdfs else "",
                "arxiv_id": "",
                "origin": "crossref",
            }
        )
    return items


def search_arxiv(query: str, limit: int = 10) -> list[dict[str, Any]]:
    params = urllib.parse.urlencode(
        {"search_query": f"all:{query}", "start": 0, "max_results": min(max(limit, 1), 50)}
    )
    xml_text = _request_text(f"https://export.arxiv.org/api/query?{params}")
    ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    root = ET.fromstring(xml_text)
    items = []
    for entry in root.findall("atom:entry", ns):
        title = " ".join((entry.findtext("atom:title", "", ns) or "").split())
        summary = " ".join((entry.findtext("atom:summary", "", ns) or "").split())
        published = entry.findtext("atom:published", "", ns) or ""
        year = int(published[:4]) if published[:4].isdigit() else None
        authors = [
            (a.findtext("atom:name", "", ns) or "").strip()
            for a in entry.findall("atom:author", ns)
        ]
        entry_id = entry.findtext("atom:id", "", ns) or ""
        doi = _norm_doi(entry.findtext("arxiv:doi", "", ns))
        arxiv_id = entry_id.rsplit("/abs/", 1)[-1]
        pdf_url = entry_id.replace("/abs/", "/pdf/")
        items.append(
            {
                "title": title,
                "authors": authors,
                "year": year,
                "doi": doi,
                "venue": "arXiv",
                "abstract": summary,
                "url": entry_id,
                "pdf_url": pdf_url,
                "arxiv_id": arxiv_id,
                "origin": "arxiv",
            }
        )
    return items


SEARCHERS = {
    "openalex": search_openalex,
    "crossref": search_crossref,
    "arxiv": search_arxiv,
}


def deduplicate_candidates(candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按 DOI 或规范化标题去重，合并来源标记。"""
    merged: dict[str, dict[str, Any]] = {}
    for item in candidates:
        doi = _norm_doi(item.get("doi"))
        title_norm = normalize_title(item.get("title", ""))
        if not title_norm:
            continue
        key = f"doi:{doi}" if doi else f"title:{title_norm}"
        if key not in merged:
            row = dict(item)
            row["doi"] = doi
            row["origins"] = sorted({row.get("origin", "unknown")})
            merged[key] = row
        else:
            current = merged[key]
            current["origins"] = sorted(set(current["origins"]) | {item.get("origin", "unknown")})
            if not current.get("abstract") and item.get("abstract"):
                current["abstract"] = item["abstract"]
            if not current.get("pdf_url") and item.get("pdf_url"):
                current["pdf_url"] = item["pdf_url"]
            if not current.get("doi") and doi:
                current["doi"] = doi
    return list(merged.values())


def make_citation_key(paper: dict[str, Any], used_keys: set[str]) -> str:
    authors = paper.get("authors") or []
    base = "Ref"
    if authors:
        surname = authors[0].split()[-1] if " " in authors[0] else authors[0]
        base = re.sub(r"[^A-Za-z]", "", surname) or "Ref"
    year = str(paper.get("year") or "nd")
    raw = f"{base}{year}"
    key = raw
    suffix = ord("a")
    while key in used_keys:
        key = f"{raw}{chr(suffix)}"
        suffix += 1
    return key


def _bib_escape(value: str) -> str:
    return (
        str(value or "")
        .replace("\\", "\\textbackslash{}")
        .replace("&", "\\&")
        .replace("%", "\\%")
        .replace("#", "\\#")
    )


def to_bibtex(paper: dict[str, Any]) -> str:
    key = paper["citation_key"]
    entry_type = "misc" if paper.get("venue") == "arXiv" and not paper.get("doi") else "article"
    lines = [f"@{entry_type}{{{key},"]
    authors = paper.get("authors") or []
    if authors:
        lines.append(f"  author = {{{' and '.join(_bib_escape(a) for a in authors)}}},")
    if paper.get("title"):
        # 双层大括号尽量保留专有名词大小写
        title = str(paper["title"]).replace("&", "\\&").replace("%", "\\%")
        lines.append(f"  title = {{{{{title}}}}},")
    if paper.get("year"):
        lines.append(f"  year = {{{paper['year']}}},")
    if paper.get("venue"):
        lines.append(f"  journal = {{{_bib_escape(paper['venue'])}}},")
    if paper.get("doi"):
        lines.append(f"  doi = {{{paper['doi']}}},")
    if paper.get("url"):
        lines.append(f"  url = {{{paper['url']}}},")
    lines.append("}")
    return "\n".join(lines)


def verify_doi_crossref(doi: str, expected_title: str) -> dict[str, Any]:
    import json

    clean = _norm_doi(doi)
    if not clean:
        return {"checked": True, "ok": False, "message": "DOI 为空"}
    url = f"https://api.crossref.org/works/{urllib.parse.quote(clean, safe='')}"
    try:
        data = json.loads(_request_text(url, timeout=20, retries=1))
        msg = data.get("message", {})
        found_title = (msg.get("title") or [""])[0]
        score = SequenceMatcher(
            None, normalize_title(found_title), normalize_title(expected_title)
        ).ratio()
        ok = score >= 0.85
        return {
            "checked": True,
            "ok": ok,
            "similarity": round(score, 3),
            "crossref_title": found_title,
            "message": "DOI 与题名匹配" if ok else f"DOI 题名不匹配（相似度 {score:.2f}）",
        }
    except HttpStatusError as exc:
        if exc.code == 404:
            # DOI 在 Crossref 不存在属于确定性错误，不能降级为“核验不可用”
            return {"checked": True, "ok": False, "message": "Crossref 不存在该 DOI（HTTP 404）"}
        return {"checked": True, "ok": None, "message": f"DOI 在线核验未完成（HTTP {exc.code}）：{exc}"}
    except Exception as exc:  # 超时、连接失败等网络异常仍允许降级为 warning
        return {"checked": True, "ok": None, "message": f"DOI 在线核验未完成：{exc}"}
