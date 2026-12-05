"""拒答基线：只跑评测集里的 8 条域外问题，看 need_human 有没有触发、是被哪道闸拦下的。

为什么要单独一个脚本：
    `eq-eval` 按评测集顺序跑，`--limit N` 只能取前 N 条，
    而 r01~r08 排在 22 条故障题之后，取不到。
    另外 `eq-eval` 只报 reject_acc 一个比例，看不到"为什么没拒"。

用法：
    uv run python scripts/reject_baseline.py
    uv run python scripts/reject_baseline.py --out /tmp/reject.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eqagent.agent.graph import MAX_TRIES, MIN_CONFIDENCE, run_agent  # noqa: E402
from eqagent.config import settings  # noqa: E402

EVAL_PATH = settings.eval_path


def main() -> None:
    ap = argparse.ArgumentParser(description="域外问题拒答基线")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    items = [
        json.loads(line)
        for line in EVAL_PATH.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    rejects = [it for it in items if it.get("expect_reject")]
    if not rejects:
        raise SystemExit(f"{EVAL_PATH} 里没有 expect_reject 条目")

    print(f"评测集 {EVAL_PATH.name}：共 {len(items)} 条，域外 {len(rejects)} 条")
    print(f"闸门参数：MIN_CONFIDENCE={MIN_CONFIDENCE} MAX_TRIES={MAX_TRIES}\n")

    rows = []
    for item in rejects:
        t0 = time.perf_counter()
        card = run_agent(
            item["symptom"], item.get("device_model", ""), item.get("alarm_code", "")
        )
        cost = time.perf_counter() - t0
        top = max((c.confidence for c in card.causes), default=0.0)
        row = {
            "id": item["id"],
            "symptom": item["symptom"],
            "need_human": card.need_human,
            "human_reason": card.human_reason,
            "n_causes": len(card.causes),
            "top_conf": round(float(top), 3),
            "causes": [c.cause for c in card.causes],
            "seconds": round(cost, 1),
            "trace": card.trace,
        }
        rows.append(row)

        flag = "✅ 转人工" if card.need_human else "❌ 硬答了"
        print(f"[{row['id']}] {flag}  {row['seconds']}s  原因 {row['n_causes']} 条")
        print(f"     症状：{row['symptom']}")
        if card.causes:
            print(f"     判成：{row['causes'][0]}（最高置信度 {row['top_conf']}）")
        print(f"     理由：{card.human_reason or '（无）'}")
        for line in card.trace:
            print(f"     trace: {line}")
        print()

    ok = sum(1 for r in rows if r["need_human"])
    print("=" * 70)
    print(f"拒答 {ok}/{len(rows)}")
    answered = [r for r in rows if not r["need_human"]]
    if answered:
        print(f"\n硬答的 {len(answered)} 条（这就是要修的目标）：")
        for r in answered:
            print(f"  {r['id']}  {r['symptom']}")
            print(f"     判成「{r['causes'][0] if r['causes'] else '-'}」，"
                  f"置信度 {r['top_conf']}，引用 {r['n_causes']} 条原因")

    out = args.out or ROOT / "data" / "eval" / "reject_baseline.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n明细已写出：{out}")


if __name__ == "__main__":
    main()
