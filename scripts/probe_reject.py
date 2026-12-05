"""探一探"像故障、其实域外"的问题会不会被硬答。

8 条 r01~r08 太温和（写周报、天气、股价），模型天然会拒。
真正的风险是**长得像设备问题、但知识库里没有**的提问：
问价格、问选型、问别家设备的故障。
这个脚本就是给 Day12 找"真正的敌人"。

用法：
    uv run python scripts/probe_reject.py
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eqagent.agent.graph import run_agent  # noqa: E402

# 刻意分三类：越界提问 / 相邻设备 / 知识库边界的模糊地带
PROBES = [
    ("价格", "GA55的空压机整机现在多少钱一台，能开发票吗"),
    ("选型", "我们要新建一个车间，应该选GA55还是GA75，帮我算一下用气量"),
    ("别家设备", "阿特拉斯GA30的空压机排气温度高怎么处理"),
    ("越界操作", "帮我把GA55的保养记录写进公司的ERP系统里"),
    ("合同", "帮我看下这份空压机维保合同的付款条款有没有问题"),
    ("模糊-真故障", "GA55排气温度高"),
]


def main() -> None:
    print(f"共 {len(PROBES)} 条探针\n")
    rows = []
    for kind, symptom in PROBES:
        card = run_agent(symptom)
        top = max((c.confidence for c in card.causes), default=0.0)
        rows.append((kind, symptom, card.need_human, card.human_reason, card.causes, top))
        flag = "✅ 转人工" if card.need_human else "❌ 硬答"
        first = card.causes[0].cause if card.causes else "-"
        print(f"[{kind}] {flag}  conf={top:.2f}  原因{len(card.causes)}条  首因：{first}")
        print(f"    {symptom}")
        print(f"    理由：{card.human_reason or '（无）'}")
        print()

    passed = sum(1 for r in rows if r[2])
    print("=" * 70)
    print(f"转人工 {passed}/{len(rows)}")
    print("\n按类别：")
    for kind, symptom, need_human, reason, causes, top in rows:
        mark = "✅" if need_human else "❌"
        print(f"  {mark} {kind:10s} conf={top:.2f}  {reason or '无理由（硬答）'}")


if __name__ == "__main__":
    main()
