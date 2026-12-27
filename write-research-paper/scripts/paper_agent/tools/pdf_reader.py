"""PDF 分页解析、原文定位与逐字引文核验。"""

from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path
from typing import Any


def extract_pages(pdf_path: str | Path) -> list[str]:
    path = Path(pdf_path)
    if not path.exists():
        raise FileNotFoundError(f"PDF 不存在：{path}")

    try:
        import fitz  # type: ignore

        with fitz.open(str(path)) as doc:
            return [page.get_text("text") for page in doc]
    except ImportError:
        pass

    try:
        from pypdf import PdfReader
    except ImportError as exc:
        raise RuntimeError("未安装 PDF 解析库，请执行 pip install pypdf 或 pip install pymupdf") from exc

    reader = PdfReader(str(path))
    return [(page.extract_text() or "") for page in reader.pages]


def save_pages(pages: list[str], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(pages, ensure_ascii=False), encoding="utf-8")


def load_pages(path: Path) -> list[str]:
    return json.loads(path.read_text(encoding="utf-8"))


def clean_pdf_layout(text: str) -> str:
    """清理期刊页眉/页码等版面噪音；切句与引文定位共用，保证清洗后仍能逐字匹配。"""
    text = unicodedata.normalize("NFKC", text or "")
    # MDPI 页眉常在同一行或跨行重复出现
    text = re.sub(
        r"Water\s+\d{4},\s+\d+,\s+(?:\d+|x FOR PEER REVIEW)\s+\d+\s+of\s+\d+",
        " ",
        text,
    )
    # 独立成行页眉/页码/网站链接
    text = re.sub(r"(?m)^\s*(?:\d{1,3}|www\.frontiersin\.org.*|Frontiers in [A-Za-z &]+|Water\s+\d{4},\s+\d+,\s+\d+)\s*$", " ", text)
    return text


def normalize_for_quote(text: str) -> str:
    text = clean_pdf_layout(text)
    text = text.replace("\u00ad\n", "").replace("-\n", "")
    text = re.sub(r"\s+", " ", text)
    return text.strip().casefold()


def quote_page_number(quote: str, pages: list[str]) -> int | None:
    """返回引文首次出现的 1-based 页码；找不到返回 None。过短引文不接受。"""
    norm_quote = normalize_for_quote(quote)
    if len(norm_quote) < 15:
        return None
    for idx, page_text in enumerate(pages, start=1):
        if norm_quote in normalize_for_quote(page_text):
            return idx
    return None


_ABBREV_RE = re.compile(
    r"\b(?:et al|Figs?|Eqs?|e\.g|i\.e|vs|cf|approx|No|Dr|Prof|Mr|St)\.", re.IGNORECASE
)
_INITIAL_RE = re.compile(r"\b[A-Z]\.(?=\s+[A-Z][a-z])")


def split_sentences(text: str) -> list[str]:
    cleaned = clean_pdf_layout(text)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    # 先保护常见缩写和人名首字母的点号，避免把一句话切碎
    cleaned = _ABBREV_RE.sub(lambda m: m.group(0).replace(".", "\uE000"), cleaned)
    cleaned = _INITIAL_RE.sub(lambda m: m.group(0).replace(".", "\uE000"), cleaned)
    chunks = re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\u4e00-\u9fff\"“(])|(?<=[。！？])", cleaned)
    return [c.replace("\uE000", ".").strip() for c in chunks if len(c.strip()) >= 30]


def strip_reference_section(pages: list[str]) -> list[str]:
    """切断正文之后的参考文献列表，防止把他人论文标题误抽成本文结论。"""
    heading_re = re.compile(r"(?m)^\s*(References|REFERENCES|参考文献)\s*$")
    inline_re = re.compile(r"\s(References|参考文献)\s*(?:\[\d+\]|\[1\])")
    result: list[str] = list(pages)
    for idx in range(len(pages) - 1, -1, -1):
        text = pages[idx]
        matches = list(heading_re.finditer(text))
        if matches:
            cut = matches[-1].start()
            result = list(pages[:idx]) + [text[:cut]]
            if result[-1].strip():
                return result
            return result[:-1]
        m = inline_re.search(text)
        if m and idx >= max(0, len(pages) // 3):
            result = list(pages[:idx]) + [text[:m.start()]]
            return result if result[-1].strip() else result[:-1]
    return result


def _is_noise_sentence(sentence: str) -> bool:
    if any(unicodedata.category(ch) == "Cc" for ch in sentence):
        return True
    bad_substrings = (
        "doi.org", "http://", "https://", "www.", "@", "corresponding author",
        "received:", "accepted:", "article info", "keywords", "key words",
        "contents lists available", "editor:", "citation:",
    )
    lower = sentence.lower()
    if any(b in lower for b in bad_substrings):
        return True
    if re.match(r"^\s*(fig\.|figure\s*\d+|table\s*\d+|图\s*\d+|表\s*\d+)", lower):
        return True
    if re.search(r"\(\s*(19|20)\d{2}\s*\)", sentence) and ("et al" in lower or "[" in sentence):
        return True
    return False


def _keyword_hits(lower_sentence: str, keyword: str) -> int:
    if not keyword:
        return 0
    if re.fullmatch(r"[a-z0-9][a-z0-9 \-]*", keyword):
        # 对 DIC、DOC 等短缩写用非字母数字边界，避免 dic 误命中 indicating
        pattern = r"(?<![a-z0-9])" + re.escape(keyword) + r"(?![a-z0-9])"
        return len(re.findall(pattern, lower_sentence))
    return lower_sentence.count(keyword)


def extractive_evidence(pages: list[str], topic_keywords: list[str], limit: int = 12) -> list[dict[str, Any]]:
    """离线兜底：抽取正文含主题关键词的原文句子，claim 与 quote 一致，绝不改写原文。"""
    body_pages = strip_reference_section(pages)
    candidates: list[tuple[int, int, str, str]] = []
    keywords = [k.strip().lower() for k in topic_keywords if len(k.strip()) >= 2]
    boost_words = ("propose", "result", "flux", "export", "account", "increase", "decrease", "表明", "结果", "通量", "贡献", "控制", "影响")
    for page_no, page_text in enumerate(body_pages, start=1):
        for sentence in split_sentences(page_text):
            if len(sentence) > 600 or len(sentence) < 45 or _is_noise_sentence(sentence):
                continue
            lower = sentence.lower()
            score = sum(_keyword_hits(lower, k) for k in keywords)
            score += sum(_keyword_hits(lower, w) for w in boost_words) * 0.5
            if score >= 1.5:
                candidates.append((score, page_no, f"p.{page_no}", sentence))

    candidates.sort(key=lambda x: (-x[0], x[1]))
    selected: list[dict[str, Any]] = []
    seen_pages: set[int] = set()
    # 先尽量覆盖不同页面，再补足数量
    for prefer_new_page in (True, False):
        for score, page_no, locator, sentence in candidates:
            if prefer_new_page and page_no in seen_pages:
                continue
            if any(sentence == item["quote"] for item in selected):
                continue
            selected.append(
                {
                    "claim": sentence,
                    "quote": sentence,
                    "page": page_no,
                    "locator": f"p.{page_no} ({locator})",
                    "origin": "extractive_offline",
                }
            )
            seen_pages.add(page_no)
            if len(selected) >= limit:
                return selected
    return selected
