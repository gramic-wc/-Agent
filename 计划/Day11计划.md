# Day 11 计划 · 2 小时（2026-12-04，人工核对 20 条引用）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development
> when handing this to subagents, or superpowers:executing-plans when running it inline.
> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 从真实作业卡中抽取 20 条去重的手册引用，逐条打开 PDF 对应页核对，确保至少 18/20 条能支撑原结论。

**Architecture:** 先用脚本批量生成审计清单，再由人工逐页核对。脚本只负责收集引用和去重，不替人判断证据是否成立；最终通过/失败由审计表记录。

**Tech Stack:** Python、LangGraph、Pydantic、PyMuPDF、PowerShell、Markdown。

**Spec:** [学习计划.md](<D:/pi 工作文件夹/项目学习/计划/学习计划.md:498>) 的 Day11 目标。

## 全局约束

- 不重建索引、不重跑 VLM、不调 embedding、不修改切块。
- 20 条必须是不同引用；相同 `doc_id/page/block_type/quote` 只算一条。
- 至少覆盖 5 个不同故障场景，不允许 20 条都来自同一张作业卡。
- 页面编号使用人对人可见的 1-based 页码；PDF 库内部索引是 `page - 1`。
- `block_type=figure` 的 `quote` 来自 VLM 描述，不是 PDF 图层里的原文；核对对象是图纸内容和 VLM 描述是否一致。
- 合格线：至少 **18/20** 条“引文能支撑结论”，并且页面必须正确。

## 0. 当前基线

Day10 已完成并验证：

| 项目 | 当前结果 |
| --- | --- |
| 单元测试 | 12/12 |
| 正文 exact | GA55 3/3、YE3-160M 3/3 |
| VMC850 元数据 | top3 3/3 |
| 工单故障码 | E-201 / ALM 2021 / E-305 均 3/3 |
| W1 | 术语 8/8、口语 8/8、图纸 3/3 |
| 索引 | 1956==1956、孤儿点 0、不一致 0.0% |
| Day9 作业卡 | 三场景手册引用覆盖率均 100% |

### 0.1 为什么不能固定“每个故障 4 条”

实际作业卡中，不同原因可能引用同一页、同一段文字。直接按“每个故障挑 4 条”会产生重复核对。

Day11 的正确口径：

1. 先在整个评测集中收集结构化手册引用；
2. 按 `doc_id + page + block_type + quote` 去重；
3. 至少覆盖 5 个不同故障；
4. 总数达到 20 条后停止。

### 0.2 三种引用类型怎么核对

| 类型 | PDF 上应该看什么 | 什么情况算通过 |
| --- | --- | --- |
| `text` | 对应页正文 | 引文表达的事实确实在该页出现 |
| `table` | 对应页表格 | 表头、数值或处理项能支撑原因/步骤 |
| `figure` | 对应页图片 | VLM 描述与图中部件、编号、结构一致 |

抽取文本可能多空格、少标点，不能因为排版差异直接判失败；关键是事实、页码、图表位置是否一致。

---

## Task 1: 生成 20 条去重引用清单

**Files:**
- Create: `scripts/export_citation_audit.py`
- Create output: `计划/Day11任务资料/1. 引用核对清单.md`
- Consume: `data/eval/dev.jsonl`（**不是** `data/dev.jsonl`）

**Interfaces:**
- Consumes: `run_agent(symptom, device_model="", alarm_code="") -> WorkCard`
- Produces: Markdown 表格，字段为场景、原因、文档、页码、块类型、引文。

> ⚠️ **本步的原始示例已在本轮实测中修正两处**（下方代码块保留原始形状，以这里为准）：
>
> 1. `EVAL_PATH` 原写 `ROOT / "data" / "dev.jsonl"`，但那个路径下只有一个 0 字节空文件，
>    评测集权威源是 `src/eqagent/config.py:51` 的 `settings.eval_path`
>    （`data/eval/dev.jsonl`，22 条故障 + 8 条域外）。踩过：原样跑会报
>    `RuntimeError: 只收集到 0 条去重手册引用，未达到 20`。
> 2. `MAX_SCENARIOS = 12` 与"卡内 `seen`"都不够用——需要遍历**全部**非 `expect_reject` 条目，
>    并且 `seen` 跨卡共享。实际实现见 `scripts/export_citation_audit.py`。

### Step 1: 创建资料目录

- [x] 在项目根目录执行：

```powershell
New-Item -ItemType Directory -Force "计划\Day11任务资料"
```

### Step 2: 创建导出脚本

- [x] 新建 `scripts/export_citation_audit.py`：

```python
from __future__ import annotations

import json
from pathlib import Path

from eqagent.agent.graph import run_agent
from eqagent.config import ROOT

EVAL_PATH = ROOT / "data" / "dev.jsonl"
OUT_PATH = ROOT / "计划" / "Day11任务资料" / "1. 引用核对清单.md"
TARGET_COUNT = 20
MAX_SCENARIOS = 12


def unique_manual_citations(card):
    seen = set()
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

    selected = []
    scenario_ids = set()
    for item in items[:MAX_SCENARIOS]:
        card = run_agent(
            item["symptom"],
            item.get("device_model", ""),
            item.get("alarm_code", ""),
        )
        found = unique_manual_citations(card)
        if not found:
            continue
        scenario_ids.add(item["id"])
        for cause, citation in found:
            selected.append((item["id"], cause, citation))
            if len(selected) >= TARGET_COUNT and len(scenario_ids) >= 5:
                break
        if len(selected) >= TARGET_COUNT and len(scenario_ids) >= 5:
            break

    selected = selected[:TARGET_COUNT]
    if len(selected) < TARGET_COUNT:
        raise RuntimeError(
            f"只收集到 {len(selected)} 条去重手册引用，未达到 {TARGET_COUNT}"
        )
    if len(scenario_ids) < 5:
        raise RuntimeError(
            f"只覆盖 {len(scenario_ids)} 个故障，未达到 5 个"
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
    OUT_PATH.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"wrote={OUT_PATH}")
    print(f"citations={len(selected)} scenarios={len(scenario_ids)}")


if __name__ == "__main__":
    main()
```

### Step 3: 运行导出脚本

- [x] 执行：

```powershell
uv run python scripts/export_citation_audit.py
```

预期输出：

```text
wrote=D:\pi 工作文件夹\项目学习\计划\Day11任务资料\1. 引用核对清单.md
citations=20 scenarios=...
```

其中 `scenarios` 必须大于等于 5。

### Step 4: 检查去重和场景覆盖

- [x] 打开 `1. 引用核对清单.md`，确认：

  - 正好 20 行 `C01~C20`；
  - 没有两条完全相同的 `文档 + 页码 + 块类型 + 引文`；
  - 至少出现 5 个不同场景 ID；
  - 每行都有非零页码。

### Step 5: 提交导出工具

- [x] 提交：

```powershell
git add scripts/export_citation_audit.py "计划/Day11任务资料/1. 引用核对清单.md"
git commit -m "docs(day11): export citation audit sample"
```

---

## Task 2: 建立人工核对表

**Files:**
- Create: `计划/Day11任务资料/2. 引用核对表.md`

**Interfaces:**
- Consumes: `1. 引用核对清单.md` 的 `C01~C20`。
- Produces: 20 条人工判定及错误类型。

### Step 1: 创建表头

- [x] 新建 `计划/Day11任务资料/2. 引用核对表.md`：

```markdown
# Day11 引用人工核对表

判定口径：

- PASS：页码、块类型、引文事实都能支撑原因。
- PASS-FORMAT：内容能支撑原因，但抽取文本有空格、换行或缺标点。
- FAIL-PAGE：页码错误。
- FAIL-SUPPORT：页面正确，但引文不能支撑该原因。
- FAIL-FIGURE：图纸 VLM 描述与图中内容明显不一致。

| ID | 结论/原因 | PDF 文档 | 页码 | 实际看到的内容摘要 | 判定 | 备注 |
| --- | --- | --- | --- | --- | --- | --- |
```

### Step 2: 逐条核对

- [x] 对 `C01~C20` 每条执行：

  1. 在 `data/manuals` 中找到对应 PDF；
  2. 打开引用页码；
  3. 对 `text/table` 找原句、表头或数值；
  4. 对 `figure` 打开图片，核对 VLM 描述中的部件和编号；
  5. 填入“实际看到的内容摘要”；
  6. 选择 PASS / PASS-FORMAT / FAIL-PAGE / FAIL-SUPPORT / FAIL-FIGURE。

### Step 3: 计算通过率

- [x] 统计：

```text
有效支持 = PASS + PASS-FORMAT
支持率 = 有效支持 / 20
页码正确率 = 非 FAIL-PAGE / 20
```

合格线：

- 有效支持至少 `18/20`；
- 页码正确至少 `18/20`；
- FAIL-FIGURE 单独列出，不能算格式问题。

### Step 4: 按错误类型归类

- [x] 在核对表末尾分别记录 `FAIL-PAGE`、`FAIL-SUPPORT`、`FAIL-FIGURE`：

  - 每一类写实际数量和对应的 `Cxx` 编号；
  - 没有出现的类别写 `0`；
  - 不能只写“有些失败”，必须能定位到具体条目。

---

## Task 3: 失败定位

**Files:**
- Modify: `计划/Day11任务资料/2. 引用核对表.md`

**Interfaces:**
- Consumes: `FAIL-*` 条目。
- Produces: 每类失败的下一步定位结论。

### Step 1: 页码类失败

- [x] 若出现 `FAIL-PAGE`，先检查：

```powershell
rg -n "pno \+ 1|page" src\eqagent\ingest\parse.py src\eqagent\ingest\chunker.py
```

判断：

- 所有引用普遍差 1 页 → 页码基准错误；
- 只有个别引用错页 → 检索/映射错误，不是页码规则问题。

Day11 只记录定位结论，不现场改解析和重建索引。

### Step 2: 支持性失败

- [x] 若 `FAIL-SUPPORT`：

  - 引文只提到设备名、页眉、目录 → 检索到了低信息页；
  - 引文在同页但不是该原因 → rerank/诊断引用选择错误；
  - 页码正确且原文确实不能支持原因 → 让该原因进入人工确认，不能保留高置信度。

记录时应写清是“检索页错”还是“判因引用错”。

### Step 3: 图纸类失败

- [x] 若 `FAIL-FIGURE`：

  - 先区分图片本身看不清，还是 VLM 编造了部件；
  - 引用核对针对 VLM 描述，不能要求图纸像素里出现原文字；
  - 记录 `image_path`、`figure_no` 和具体错误描述。

---

## Task 4: 记录指标和交接

**Files:**
- Modify: `docs/metrics.md`
- Modify: `计划/学习计划.md`

### Step 1: 写 metrics

- [x] 在 `docs/metrics.md` 追加 Day11 行，必须包含：

  - 抽样 20 条；
  - 有效支持数；
  - 支持率；
  - 页码正确率；
  - FAIL-PAGE / FAIL-SUPPORT / FAIL-FIGURE 数量；
  - 是否达到 18/20。

### Step 2: 写 Day11 一句话交接

- [x] 在 `计划/学习计划.md` 的 Day11 下方记录核对表末尾的真实汇总：

  - 有效支持数 / 20；
  - 页码正确数 / 20；
  - 最多的失败类型；
  - 下一项要定位的具体问题。

数字必须从 `2. 引用核对表.md` 汇总，不在计划里预填猜测值。

### Step 3: 最终验收

| 检查项 | 合格线 |
| --- | --- |
| 去重引用数 | 20 |
| 覆盖故障场景 | ≥5 |
| 有效支持 | ≥18/20 |
| 页码正确 | ≥18/20 |
| 图表引用 | 单独核对，不按文本命中处理 |
| 未重建索引/VLM/切块 | 是 |

### Step 4: 提交

```powershell
git status --short
git add "计划/Day11任务资料/1. 引用核对清单.md" "计划/Day11任务资料/2. 引用核对表.md" docs/metrics.md 计划/学习计划.md
git commit -m "docs(day11): audit twenty citations against source pages"
```

---

## 执行交接

这份计划适合两种执行方式：

1. **人工主导**：你按 Task 1 生成清单，再逐页核对；我只做代码和统计检查。
2. **同会话执行**：我在当前会话完成导出工具，再逐步等你确认 20 条人工判断。

Day11 的核心不是再调检索，而是拿到“引用是否真的能支撑结论”的第一手证据。
