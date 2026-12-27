"""OpenAI 兼容的大模型客户端（仅使用 Python 标准库）。"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


def load_dotenv(path: Path) -> None:
    """读取简单 KEY=VALUE 格式的 .env，不覆盖已有环境变量。"""
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def extract_json(text: str) -> Any:
    """从模型输出中提取 JSON 对象或数组，兼容 Markdown 代码围栏。"""
    cleaned = text.strip()
    if cleaned.startswith("```"):
        lines = cleaned.splitlines()
        lines = [ln for ln in lines if not ln.strip().startswith("```")]
        cleaned = "\n".join(lines).strip()

    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch not in "[{":
            continue
        try:
            value, _ = decoder.raw_decode(cleaned[idx:])
            return value
        except json.JSONDecodeError:
            continue
    raise ValueError(f"模型输出中未找到有效 JSON：{text[:300]}")


class LLMClient:
    def __init__(
        self,
        api_key: str,
        base_url: str,
        model: str,
        timeout: int = 120,
        json_mode: bool = False,
    ) -> None:
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout = timeout
        self.json_mode = json_mode

    @classmethod
    def from_env(cls, dotenv_path: Path | None = None) -> "LLMClient | None":
        if dotenv_path is not None:
            load_dotenv(dotenv_path)
        api_key = os.getenv("LLM_API_KEY", "").strip()
        model = os.getenv("LLM_MODEL", "").strip()
        if not api_key or not model:
            return None
        base_url = os.getenv("LLM_BASE_URL", "https://api.openai.com/v1").strip()
        timeout = int(os.getenv("LLM_TIMEOUT", "120"))
        json_mode = os.getenv("LLM_JSON_MODE", "0") == "1"
        return cls(api_key, base_url, model, timeout=timeout, json_mode=json_mode)

    def chat(self, system: str, user: str, temperature: float = 0.2) -> str:
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "temperature": temperature,
        }
        if self.json_mode:
            payload["response_format"] = {"type": "json_object"}

        req = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            headers={
                "Content-Type": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                body = json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")[:500]
            raise RuntimeError(f"LLM 请求失败 HTTP {exc.code}: {detail}") from exc
        except urllib.error.URLError as exc:
            raise RuntimeError(f"LLM 网络连接失败: {exc.reason}") from exc

        try:
            return body["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError) as exc:
            raise RuntimeError(f"无法解析 LLM 响应结构：{str(body)[:500]}") from exc

    def chat_json(self, system: str, user: str, temperature: float = 0.2) -> Any:
        raw = self.chat(system, user, temperature=temperature)
        try:
            return extract_json(raw)
        except ValueError:
            # 部分模型第一次会带解释文字，追加一次严格纠正请求
            repaired = self.chat(
                system,
                f"请把下面这段内容严格转换为合法 JSON，只输出 JSON 本身：\n\n{raw[:8000]}",
                temperature=0,
            )
            return extract_json(repaired)
