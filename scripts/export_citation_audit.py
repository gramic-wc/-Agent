"""导出 Day11 引用核对清单：从评测集跑作业卡，收集去重手册引用。

去重口径（全局，不是每张卡各去各的），两个条件任一生效即视为重复：
    1. chunk_id 已经出现过（同一块被两张卡引用）；
    2. 正文指纹已经出现过（同一段话在不同页各印一次）。

为什么要两条：只按 chunk_id 会漏掉"同一段印在两页"——Day11 实测 SINUMERIK
合订本里 G60/G601 那段在 p157 与 p379 各印一次，块不同但内容逐字相同；
只按引文指纹又会误合并——quote 现在是按原因摘出的窗口，同一块能摘出两个
不同窗口（修复中间态实测 p30 table:48 的 C01/C03 就是同一块的两个窗口）。
两条一起用才既合得掉重复、又不会把不同证据当成一条。
"""

from __future__ import annotations

import hashlib
import json
import re

from pathlib import Path

from eqagent.agent.graph import run_agent
from eqagent.config import ROOT, settings

EVAL_PATH = settings.eval_path  # data/eval/dev.jsonl，评测集权威源
OUT_PATH = ROOT / "计划" / "Day11任务资料" / "1. 引用核对清单.md"
# 每条场景的作业卡结果落盘缓存。跑满一遍要 15 分钟且要调 LLM，
# 中途被打断就得从头再来——缓存之后重跑只补没跑过的场景。
CACHE_DIR = ROOT / "data" / "cache" / "day11_citations"
TARGET_COUNT = 20
MIN_SCENARIOS = 5


_WS = re.compile(r"\s+")
# 抽取常把页脚印刷页码粘在正文末尾（同一段话在 p157 尾随 `150`、p379 尾随
# `372`），这个数字不是正文，不剥掉同一段话就会因页码不同而算成两条。
_FOOTER_NO = re.compile(r"\d{1,4}$")


def content_fingerprint(text: str) -> str:
    body = _FOOTER_NO.sub("", _WS.sub("", text or ""))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _cache_path(scenario_id: str) -> Path:
    return CACHE_DIR / f"{scenario_id}.json"


def load_cached(scenario_id: str) -> list[dict] | None:
    """取某场景已导出的引用（每条形如 cause/citation 的 dump）。"""
    path = _cache_path(scenario_id)
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as exc:
        print(f"[{scenario_id}] 缓存损坏，忽略：{exc}", flush=True)
        return None


def save_cached(scenario_id: str, rows: list[dict]) -> None:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    _cache_path(scenario_id).write_text(
        json.dumps(rows, ensure_ascii=False), encoding="utf-8"
    )


def _rows_of(card) -> list[dict]:
    """把一张卡的引用摊平成可缓存的行；去重留到合并阶段统一做。"""
    return [
        {"cause": cause.cause, "citation": citation.model_dump()}
        for cause in card.causes
        for citation in cause.citations
        if citation.source_type == "manual" and citation.page > 0
    ]


def _citation_of(row: dict) -> object:
    from eqagent.schema import Citation

    return Citation(**row["citation"])


def unique_manual_citations(card, seen: set) -> list[tuple[str, object]]:
    """只保留手册来源、页码大于 0、且块和正文都没在 seen 里出现过的引用。"""
    rows = []
    for cause in card.causes:
        for citation in cause.citations:
            if citation.source_type != "manual" or citation.page <= 0:
                continue
            chunk_key = citation.chunk_id or (
                citation.doc_id,
                citation.page,
                citation.block_type,
            )
            text_key = (citation.doc_id, content_fingerprint(citation.quote))
            if chunk_key in seen or text_key in seen:
                continue
            seen.add(chunk_key)
            seen.add(text_key)
            rows.append((cause.cause, citation))
    return rows


def main() -> None:
    items = [
        json.loads(line)
        for line in EVAL_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    items = [item for item in items if not item.get("expect_reject")]

    # 第一轮：只跑缓存里没有的场景，跑完立刻落盘，中断了下次接着跑。
    for item in items:
        if load_cached(item["id"]) is not None:
            print(f"[{item['id']}] 命中缓存", flush=True)
            continue
        card = run_agent(
            item["symptom"],
            item.get("device_model", ""),
            item.get("alarm_code", ""),
        )
        rows = _rows_of(card)
        save_cached(item["id"], rows)
        print(f"[{item['id']}] 已算并缓存 {len(rows)} 条引用", flush=True)

    # 第二轮：按评测集顺序合并去重，凑够 20 条且 ≥5 个场景就停。
    seen: set = set()
    selected = []
    scenario_ids: set[str] = set()
    for item in items:
        rows = load_cached(item["id"]) or []
        found = []
        for row in rows:
            citation = _citation_of(row)
            chunk_key = citation.chunk_id or (
                citation.doc_id,
                citation.page,
                citation.block_type,
            )
            text_key = (citation.doc_id, content_fingerprint(citation.quote))
            if chunk_key in seen or text_key in seen:
                continue
            seen.add(chunk_key)
            seen.add(text_key)
            found.append((row["cause"], citation))
        if not found:
            print(f"[{item['id']}] 无新增手册引用（累计 {len(selected)}）", flush=True)
            continue
        scenario_ids.add(item["id"])
        for cause, citation in found:
            selected.append((item["id"], cause, citation))
            if len(selected) >= TARGET_COUNT and len(scenario_ids) >= MIN_SCENARIOS:
                break
        print(
            f"[{item['id']}] +{len(found)} 条（累计 {len(selected)} 条 / "
            f"{len(scenario_ids)} 个场景）",
            flush=True,
        )
        if len(selected) >= TARGET_COUNT and len(scenario_ids) >= MIN_SCENARIOS:
            break

    selected = selected[:TARGET_COUNT]
    if len(selected) < TARGET_COUNT:
        raise RuntimeError(
            f"只收集到 {len(selected)} 条去重手册引用，未达到 {TARGET_COUNT}"
        )
    if len(scenario_ids) < MIN_SCENARIOS:
        raise RuntimeError(
            f"只覆盖 {len(scenario_ids)} 个故障，未达到 {MIN_SCENARIOS} 个"
        )

    lines = [
        "# Day11 引用核对清单",
        "",
        "| ID | 场景 | 原因 | 文档 | 页码 | 块类型 | 图号 | chunk_id | 引文 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for i, (scenario_id, cause, citation) in enumerate(selected, 1):
        quote = citation.quote.replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| C{i:02d} | {scenario_id} | {cause} | "
            f"{citation.doc_id} | {citation.page} | {citation.block_type} | "
            f"{citation.figure_no or '-'} | {citation.chunk_id or '-'} | "
            f"{quote} |"
        )
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote={OUT_PATH}")
    print(f"citations={len(selected)} scenarios={len(scenario_ids)}")


if __name__ == "__main__":
    main()
