"""工作区目录与共享状态管理。"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def paths(root: str | Path) -> dict[str, Path]:
    root = Path(root).resolve()
    return {
        "root": root,
        "state": root / "state.json",
        "papers": root / "papers",
        "evidence_dir": root / "evidence",
        "sections_dir": root / "sections",
        "reviews_dir": root / "reviews",
        "output": root / "output",
        "candidates": root / "candidates.json",
        "download_manifest": root / "download_manifest.json",
        "abstract_only_notes": root / "abstract_only_notes.json",
        "domain_keywords": root / "domain_keywords.json",
    }


def ensure_workspace(root: str | Path, topic: str = "") -> dict[str, Any]:
    p = paths(root)
    for key in ("root", "papers", "evidence_dir", "sections_dir", "reviews_dir", "output"):
        p[key].mkdir(parents=True, exist_ok=True)

    if p["state"].exists():
        state = load_state(p["root"])
        if topic:
            state["topic"] = topic
            save_state(p["root"], state)
        return state

    state: dict[str, Any] = {
        "schema_version": 1,
        "topic": topic,
        "paper_type": "research",
        "language": "zh",
        "citation_style": "GB/T 7714-2015",
        "research_questions": [],
        "queries": [],
        "candidates": [],
        "selected_ids": [],
        "papers": {},
        "evidence": [],
        "outline": [],
        "sections": {},
        "reviews": {},
        "status": "initialized",
        "history": [],
        "created_at": utc_now(),
    }
    save_state(p["root"], state)
    return state


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def load_state(root: str | Path) -> dict[str, Any]:
    state_file = paths(root)["state"]
    if not state_file.exists():
        raise FileNotFoundError(f"工作区尚未初始化：{state_file}，请先运行 init 或 demo")
    return json.loads(state_file.read_text(encoding="utf-8"))


def save_state(root: str | Path, state: dict[str, Any]) -> None:
    write_json(paths(root)["state"], state)


def write_json(path: Path, data: Any) -> None:
    import tempfile

    path.parent.mkdir(parents=True, exist_ok=True)
    # 使用独立临时文件避免并发写时互相覆盖同名 .tmp
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, ensure_ascii=False, indent=2))
        os.replace(tmp, path)
    finally:
        if tmp.exists():
            tmp.unlink()


def read_prompt(name: str) -> str:
    prompt_path = PROJECT_ROOT / "prompts" / name
    return prompt_path.read_text(encoding="utf-8")


def record_history(state: dict[str, Any], action: str, detail: str = "") -> None:
    state.setdefault("history", []).append(
        {"time": utc_now(), "action": action, "detail": detail}
    )


def next_code(existing: list[str], prefix: str, width: int = 3) -> str:
    max_num = 0
    for item in existing:
        if item.startswith(prefix):
            try:
                max_num = max(max_num, int(item[len(prefix):]))
            except ValueError:
                continue
    return f"{prefix}{max_num + 1:0{width}d}"
