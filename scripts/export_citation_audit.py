"""导出 Day11 引用核对清单：从评测集跑作业卡，收集去重手册引用。

去重口径（全局，不是每张卡各去各的）：
    doc_id + page + block_type + quote[:120]
"""

from __future__ import annotations

import json

from eqagent.agent.graph import run_agent
from eqagent.config import ROOT, settings

EVAL_PATH = settings.eval_path  # data/eval/dev.jsonl，评测集权威源
OUT_PATH = ROOT / "计划" / "Day11任务资料" / "1. 引用核对清单.md"
TARGET_COUNT = 20
MIN_SCENARIOS = 5


def unique_manual_citations(card, seen: set) -> list[tuple[str, object]]:
    """只保留手册来源、页码大于 0、且没在 seen 里出现过的引用。"""
    rows = []
    for cause in card.causes:
        for citation in cause.citations:
            if citation.source_type != "manual" or citation.page <= 0:
                continue
            key = (
                citation.doc_id,
                citation.page,
                citation.block_type,
                citation.quote[:120],
            )
            if key in seen:
                continue
            seen.add(key)
            rows.append((cause.cause, citation))
    return rows


def main() -> None:
    items = [
        json.loads(line)
        for line in EVAL_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    items = [item for item in items if not item.get("expect_reject")]

    seen: set = set()
    selected = []
    scenario_ids: set[str] = set()
    for item in items:
        card = run_agent(
            item["symptom"],
            item.get("device_model", ""),
            item.get("alarm_code", ""),
        )
        found = unique_manual_citations(card, seen)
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
        "| ID | 场景 | 原因 | 文档 | 页码 | 块类型 | 图号 | 引文 |",
        "| --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for i, (scenario_id, cause, citation) in enumerate(selected, 1):
        quote = citation.quote.replace("|", "\\|").replace("\n", " ")
        lines.append(
            f"| C{i:02d} | {scenario_id} | {cause} | "
            f"{citation.doc_id} | {citation.page} | {citation.block_type} | "
            f"{citation.figure_no or '-'} | "
            f"{quote} |"
        )
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote={OUT_PATH}")
    print(f"citations={len(selected)} scenarios={len(scenario_ids)}")


if __name__ == "__main__":
    main()
