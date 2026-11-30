"""列出当前 API Key 实际可访问的模型 ID。"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eqagent.config import settings  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser(description="列出当前 API Key 可访问的模型")
    ap.add_argument(
        "--filter",
        default="vl",
        help="只显示 ID 中包含该字符串的模型；默认 vl，传空字符串可看全部",
    )
    args = ap.parse_args()

    if not settings.has_key:
        raise SystemExit("未配置 DASHSCOPE_API_KEY，请先检查 .env")

    url = settings.base_url.rstrip("/") + "/models"
    try:
        response = httpx.get(
            url,
            headers={"Authorization": f"Bearer {settings.api_key}"},
            timeout=30,
        )
        response.raise_for_status()
    except httpx.HTTPStatusError as exc:
        raise SystemExit(
            f"模型列表请求失败：HTTP {exc.response.status_code} {exc.response.text[:500]}"
        ) from exc
    except httpx.HTTPError as exc:
        raise SystemExit(f"模型列表请求失败：{exc}") from exc

    payload = response.json()
    rows = payload.get("data", payload if isinstance(payload, list) else [])
    keyword = args.filter.strip().lower()
    model_ids = sorted(
        str(row.get("id") or row.get("model") or "")
        for row in rows
        if isinstance(row, dict)
    )
    matched = [model for model in model_ids if model and keyword in model.lower()]

    print(f"API: {url}")
    print(f"模型总数: {len(model_ids)}，筛选: {args.filter or '(全部)'}，命中: {len(matched)}")
    print("\n".join(matched))


if __name__ == "__main__":
    main()
