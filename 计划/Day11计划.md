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

> **上面的代码块是最初的形状，实际落地的脚本已经长得不一样了。**
> 不要照抄上面那段去跑，它只用来对照"原来想怎么写"。以
> [`scripts/export_citation_audit.py`](../scripts/export_citation_audit.py) 为准，
> 相对最初版本有四处改动：
>
> | 改动 | 为什么 |
> | --- | --- |
> | 表头多一列 `chunk_id` | 去重和回溯都要靠它，`doc_id+page` 不足以唯一标识一个块 |
> | `seen` 由 `main` 传入、跨卡共享 | 原版每张卡各建一个 `seen`，只在卡内去重，跨卡重复全漏 |
> | 去重 key 换成 `chunk_id` **或** 内容指纹 | 同一段落换页重复印时会逃过合并（见 Step 4 的三版对比） |
> | 加逐场景磁盘缓存，`main` 拆两轮 | 14 分钟的活一次跑完会被超时打断，必须能断点续跑 |

### Step 3: 运行导出脚本

- [x] 执行：

```powershell
uv run python scripts/export_citation_audit.py
```

实际输出：

```text
wrote=D:\pi 工作文件夹\项目学习\计划\Day11任务资料\1. 引用核对清单.md
citations=20 scenarios=16
```

`scenarios=16` 远超"≥5"的要求。

**关于耗时（踩过的坑）**：22 个场景完整跑一遍约 14 分钟，超过命令超时窗口，
前三次都跑到一半被掐断、只能从头再来。脚本为此加了**逐场景磁盘缓存**
`data/cache/day11_citations/{dXX}.json`：

```text
第一轮：只跑缓存里没有的场景，每算完一条立刻落盘
第二轮：完全离线，读缓存、按评测集顺序去重、凑够 20 条
```

于是中断后重跑只补缺失的场景。要跑长任务时用后台方式，按需看日志：

```powershell
nohup uv run python scripts/export_citation_audit.py > /tmp/export_run.log 2>&1 &
tail -f /tmp/export_run.log
```

### Step 4: 检查去重和场景覆盖

- [x] 打开 `1. 引用核对清单.md`，确认：

  - 正好 20 行 `C01~C20`；
  - 没有两条完全相同的 `文档 + 页码 + 块类型 + 引文`；
  - 至少出现 5 个不同场景 ID；
  - 每行都有非零页码。

**本轮实测：** 20 条 = 20 个唯一 `chunk_id` = 20 个唯一内容指纹；
场景 16 个；页码全部非零。

去重口径本轮改过两次，值得记下来，因为第一版的去重是**漏的**：

| 版本 | key | 失败在哪 |
| --- | --- | --- |
| 首版 | `doc_id + page + block_type + quote[:120]` | 同一段落在两页各印一次就逃过合并（首版 C19/C20 就是这么来的） |
| 第二版 | `doc_id + block_type + 正文指纹` | 反了：`_excerpt` 让同一块能摘出两个不同窗口，被误算成两条不同证据 |
| 最终版 | `chunk_id` **或** `(doc_id, 内容指纹)` 任一相同即重复 | 两条一起用，才既合得掉跨页重复、又不误合并不同证据 |

### Step 5: 提交导出工具

- [x] 提交：

```powershell
git add scripts/export_citation_audit.py "计划/Day11任务资料/1. 引用核对清单.md"
git commit -m "docs(day11): export citation audit sample"
```

首版清单提交为 `8009607`；修完缺陷重跑后，最终版本与核对表一起提交为 `c78d0b6`。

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

**实际用的表多一列、也改了列名**（7 列 → 8 列）：

```markdown
| ID | 场景 | 结论/原因 | 文档 | 页码 | 引文里实际有什么 | 判定 | 备注 |
```

改动理由：

| 变化 | 为什么 |
| --- | --- |
| 加 `场景` 列 | 一个原因可能出现在多个场景里；复核时要能回到评测集那一条（d01…） |
| `实际看到的内容摘要` → `引文里实际有什么` | 前者暗示"整页看到什么"，会让判定滑向"整页有没有"；改后强制盯着引文 |
| `PDF 文档` → `文档` | 表里只放 `doc_id`，路径在 `data/manuals` 下按名字搜得到，放全路径会把表撑爆 |

另外表头后面补了两段说明（核对对象、页码口径），因为它们直接决定判定边界：
判的是清单里那段引文本身，页码一律指 PDF 物理页（`parse.py:293` 的 `pno + 1`）。

### Step 2: 逐条核对

- [x] 对 `C01~C20` 每条执行：

  1. 在 `data/manuals` 中找到对应 PDF；
  2. 打开引用页码；
  3. 对 `text/table` 找原句、表头或数值；
  4. 对 `figure` 打开图片，核对 VLM 描述中的部件和编号；
  5. 填入“实际看到的内容摘要”；
  6. 选择 PASS / PASS-FORMAT / FAIL-PAGE / FAIL-SUPPORT / FAIL-FIGURE。

**核对对象先说清楚**：判的是**清单里那一段引文本身**，不是整页原文。
作业卡给用户看的就是这段，用户据此判断"要不要翻这一页"。同页有内容但没进引文的，
按 FAIL-SUPPORT 记，并在备注写清是"窗口没覆盖"还是"整块根本没有"。

20 条完整判定见 [`2. 引用核对表.md`](Day11任务资料/2.%20引用核对表.md)，这里只记方法：

| 你要判的 | 打开什么 | 什么情况算过 |
| --- | --- | --- |
| `text` 块 | PDF 对应页正文，找引文里那句话 | 那句话在页上，且能回答"为什么是这个原因" |
| `table` 块 | 同页表格，找表头/数值 | 数值或条目直接对应原因，不是同主题的别的表 |
| `figure` 块 | `data/figure_cache/<doc>/p<页>_*.png` + 整页渲染图 | 部件名、编号与图一致；**与图矛盾**才算 FIGURE 错 |

**两个容易做错的判法（本轮都踩过）：**

1. **别按"整页有没有"判，要按"引文有没有"判。** 第一版判 C18 时说"该页没有减速撞块内容"，
   实际那行印在页上（`机床安装回零减速撞块时须注意与设定的回零方向一致！`），
   只是落在 200 字之外。判错方向会去改解析，而真正要改的是截断。
2. **判定标准要一把尺子量到底。** C06 一开始判 PASS-FORMAT（"设定值那半句也在"），
   但 C12/C15/C18 同样"引文在关键行前收尾"都判了 FAIL-SUPPORT。同一现象两种判法
   会让通过率失去意义，所以 C06 已统一降为 FAIL-SUPPORT。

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

**本轮实测：**

```text
PASS          6    C02 C12 C15 C16 C17 C18
PASS-FORMAT   7    C01 C04 C05 C08 C09 C11 C19
FAIL-PAGE     0    —
FAIL-SUPPORT  6    C03 C06 C10 C13 C14 C20
FAIL-FIGURE   1    C07
合计         20

有效支持 = 6 + 7 = 13  → 13/20 = 65.0%
页码正确 = 20/20 = 100.0%
```

**与修复前对比（8/20 = 40.0%）：救回 3 条（C05 C11 C15），恶化 0 条。**

### Step 4: 按错误类型归类

- [x] 在核对表末尾分别记录 `FAIL-PAGE`、`FAIL-SUPPORT`、`FAIL-FIGURE`：

  - 每一类写实际数量和对应的 `Cxx` 编号；
  - 没有出现的类别写 `0`；
  - 不能只写“有些失败”，必须能定位到具体条目。

**本轮归类结果：**

```text
FAIL-PAGE     0 条
FAIL-SUPPORT  6 条 → A 类窗口未覆盖 1（C06）
                     C 类判因引用错   5（C03 C10 C13 C14 C20）
FAIL-FIGURE   1 条 → C07（VLM 三处部件名错认）
```

归类时不满足于"FAIL-SUPPORT 6 条"这个数，必须再往下切一层：
**A 类改摘录能救，C 类改摘录救不了**。这一刀切下去，才知道下一步该动哪段代码——
6 条里 5 条要动的是 `self_check`，不是 `_excerpt`。

---

## Task 3: 失败定位

**Files:**
- Modify: `计划/Day11任务资料/2. 引用核对表.md`
- Create: `scripts/cite_check.py`（把下面三步固化成一条命令）

**Interfaces:**
- Consumes: `FAIL-*` 条目。
- Produces: 每类失败的下一步定位结论。

> **定位不是"再看一遍 PDF"**。这一轮的教训是：失败有三层原因，从下往上查，
> 查到哪层为止——
>
> 1. **页码错**（最底层）：引文根本不在这一页 → 查 `parse.py` 页码基准；
> 2. **窗口错**：引文在页面上，但没覆盖关键行 → 查 `_excerpt` 选中的行；
> 3. **判因错**（最上层）：整块原文里就没有这个概念 → 改摘录救不了，要改检索/判因。
>
> 顺序很重要：先证页码，再证窗口，最后才说"判因错"。
> 反过来做会把自己绕进去——第一版就把 C18 误判成"该页没有减速撞块内容"，
> 实际那行印在页上，只是被 200 字截断挡在窗口外。

### Step 1: 页码类失败

- [x] 若出现 `FAIL-PAGE`，先检查：

```powershell
rg -n "pno \+ 1|page" src\eqagent\ingest\parse.py src\eqagent\ingest\chunker.py
```

判断：

- 所有引用普遍差 1 页 → 页码基准错误；
- 只有个别引用错页 → 检索/映射错误，不是页码规则问题。

Day11 只记录定位结论，不现场改解析和重建索引。

**本轮结果：FAIL-PAGE 0 条，跳过。** 20 条按物理页码全部命中，`parse.py:293`
的 `page_no = pno + 1` 与核对口径一致。物理页 ≠ 印刷页（C02 物理 14 → 印刷 8、
C10 物理 42 → 印刷 33），这是各手册前置页数量不同造成的，不是系统性错位。

### Step 2: 支持性失败

- [x] 若 `FAIL-SUPPORT`：

  - 引文只提到设备名、页眉、目录 → 检索到了低信息页；
  - 引文在同页但不是该原因 → rerank/诊断引用选择错误；
  - 页码正确且原文确实不能支持原因 → 让该原因进入人工确认，不能保留高置信度。

记录时应写清是“检索页错”还是“判因引用错”。

**本轮结果：FAIL-SUPPORT 6 条，分成两小类。**

| 小类 | 条数 | 编号 | 判据 |
| --- | --- | --- | --- |
| A 类 · 窗口未覆盖关键行 | 1 | C06 | 整块里有关键行，引文没框住 |
| C 类 · 判因引用错 | 5 | C03 C10 C13 C14 C20 | 整块里根本没有该概念 |

**C06 的定位过程（A 类的标准动作）：**

```text
整块 1171 字，引文 383 字
`The actual outlet pressure` 在整块 pos=520
窗口 323 字就收尾 → 差约 20 字没到实测值那一行
```

成因：该块 `pressure` 高频，df 加权把最高分行判给了块首
`max. pressure, i.e. the max. allowable unloading pressure`，窗口只能从块首右扩。
**注意：调大 `QUOTE_BUDGET` 不会稳**——只会把同样问题推到别的块，
要改的是"列表型块怎么分配预算"。

**C 类 5 条的定位过程（判据是"整块里有没有"，不是"引文里有没有"）：**

```text
C03  1910 字整块：`堵塞/clog/blocked/cooler` 全无，只有 cooling water outlet
C10  105 字整块：定向示意图，`轴承/磨损` 全无
C13  504 字整块：抓刀位置设定 + NC 参数，`原点/X43` 全无
C14  1716 字整块：I/O 地址表，`负载/电流` 全无（只有机械手臂/换档泵过载）
C20  214 字整块：振动烈度限值表，`地脚/螺栓/松动` 全无
```

共同点：同一份手册、同一台设备、**主题相邻**。检索按语义相近拉进来，
`self_check` 只验"是不是手册 + 页码是否大于 0"，没验"这段到底能不能解释这个原因"。

### Step 3: 图纸类失败

- [x] 若 `FAIL-FIGURE`：

  - 先区分图片本身看不清，还是 VLM 编造了部件；
  - 引用核对针对 VLM 描述，不能要求图纸像素里出现原文字；
  - 记录 `image_path`、`figure_no` 和具体错误描述。

**本轮结果：FAIL-FIGURE 1 条（C07）。**

```text
chunk_id   GA55_instruction_book_en:p14:figure:3
image_path data/figure_cache/GA55_instruction_book_en/p14_48.png
figure_no  （空）
```

- 图片本身清晰（912×656），不是"看不清"，是 **VLM 把部件名认错**。
- 三处错：S3 门板↔急停按钮、ICD 储气罐↔干燥机、Da/Dm 安装孔位↔冷凝水排放阀。
- 同页印着 Ref. 对照表（`S3 Emergency stop button` 等），VLM 没读表、按位置猜。
- **附带发现**：`figure_no` 为空说明该图未关联图注（这本册子文字层损坏，图注抽不出）。
  对照 C02 有 `figure_no=4.3` 就全对 —— 图注是 VLM 读图的重要兜底。
- **容易漏的一步**：C10 也漏了图里的一半（只记"凹检测"、漏"凸检测"），
  但这属于**遗漏不算编造**，所以判 FAIL-SUPPORT（判因错）而不是 FAIL-FIGURE。
  区分标准：描述**与图矛盾** = FAIL-FIGURE；描述**不完整** = 不算图错。

### Step 4: 把定位动作固化成命令

- [x] 新建 `scripts/cite_check.py`，一条命令跑完上面三步：

```powershell
uv run python scripts/cite_check.py C06          # 查清单里的某一条
uv run python scripts/cite_check.py C06 --full   # 顺便打印整块原文
uv run python scripts/cite_check.py --chunk "VMC850_GSK983M_PLC使用说明:p20:text:63" --cause "回零方向设定与减速撞块不匹配"
```

它输出四段，对应上面三个 Step：

```text
① 页码对不对          PDF 该页正文 vs 引文，8 字滑窗命中率 <50% 就提示先查页码
② 引文是怎么来的      用当前代码重算；一致=_excerpt 的窗口，不一致=清单过期
③ 关键证据在哪        原因里的每个概念标成「✔引文内 / ✘窗口外 / ✘整块无」
④ 结论（线索不是判决） 只报"A 类嫌疑/C 类嫌疑/先查页码"，判定仍归人
```

设计上刻意做成**只给线索**：有些失败机器判不了。典型是 C01——
"油冷却器"这个词整块里没有，但引文给了元件出口温度限值（100/109/120℃），
人判是 PASS-FORMAT（上位指标能支撑"去查散热"），机器只会报"疑似 C 类"。
所以脚本末尾永远留着"例外：若缺的只是上位概念…要人判"。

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

实际写入 `docs/metrics.md:17` 的那一行（六项齐全）：

```text
2026-12-04（Day11）｜抽样 20 条（16 场景 / 20 唯一 chunk / 20 唯一指纹）
｜有效支持 13/20=65.0%（PASS 6 + PASS-FORMAT 7）｜页码 20/20=100%
｜FAIL-PAGE 0 / FAIL-SUPPORT 6 / FAIL-FIGURE 1｜未达 18/20
｜修前 8/20→修后 13/20｜最多失败类型：判因引用错 5 条｜单测 13/13
```

### Step 2: 写 Day11 一句话交接

- [x] 在 `计划/学习计划.md` 的 Day11 下方记录核对表末尾的真实汇总：

  - 有效支持数 / 20；
  - 页码正确数 / 20；
  - 最多的失败类型；
  - 下一项要定位的具体问题。

数字必须从 `2. 引用核对表.md` 汇总，不在计划里预填猜测值。

实际写进 `计划/学习计划.md:507-514` 的六条 bullet，每条都带编号
（C03 C10 C13 C14 C20 / C06 / C07），可以顺藤摸瓜找回核对表。

### Step 3: 最终验收

| 检查项 | 合格线 | 实测 | 结论 |
| --- | --- | --- | --- |
| 去重引用数 | 20 | 20（20 个唯一 `chunk_id` + 20 个唯一内容指纹） | ✅ |
| 覆盖故障场景 | ≥5 | 16（d01 d02 d03 d04 d05 d07 d09 d10 d11 d12 d13 d14 d16 d17 d18 d19） | ✅ |
| 有效支持 | ≥18/20 | **13/20 = 65.0%**（PASS 6 + PASS-FORMAT 7） | ❌ 未达标 |
| 页码正确 | ≥18/20 | 20/20 = 100.0%（FAIL-PAGE 0） | ✅ |
| 图表引用 | 单独核对，不按文本命中处理 | 3 条（C02 C07 C10）全部开图核对：1 条错（C07） | ✅ 已单独处理 |
| 未重建索引/VLM/切块 | 是 | 未重建；只改 `_excerpt`/`_is_low_info`/去重口径与缓存 | ✅ |

**验收结论：6 项里 5 项达标，只有"有效支持"未达 18/20。**

这条不合格不是凑数问题，而是真发现问题了——Day11 的价值就在这里。修前 8/20
（40.0%），定位并修掉四个缺陷后 13/20（65.0%），救回 C05、C11、C15，无一条恶化；
剩下 7 条失败里 **没有一条是长度问题**，5 条是判因引用错、1 条窗口差 20 字、
1 条 VLM 读图错。失败分类与下一步见 `2. 引用核对表.md` 的 Task 3 段。

### Step 4: 提交

- [x] 本轮实际执行（分两次提交）：

```powershell
# 第一次：导出工具 + 首版清单（Day11 开始时的样例）
git add scripts/export_citation_audit.py "计划/Day11任务资料/1. 引用核对清单.md"
git commit -m "docs(day11): export citation audit sample"      # 8009607

# 第二次：代码缺陷修复 + 重跑 + 核对表重做 + metrics/学习计划回填
git add .gitignore docs/metrics.md scripts/export_citation_audit.py \
        src/eqagent/agent/graph.py src/eqagent/schema.py \
        "计划/Day11任务资料/1. 引用核对清单.md" "计划/Day11任务资料/1. 引用核对清单（修复前）.md" \
        "计划/Day11任务资料/2. 引用核对表.md" "计划/Day11任务资料/2. 引用核对表（修复前）.md" \
        "计划/Day11计划.md" "计划/学习计划.md"
git commit -m "fix(cite): excerpt by relevance and audit twenty citations"   # c78d0b6
```

修复前的两份备份（`（修复前）.md`）一起入库，是为了让"8/20 → 13/20"
这个对比可复查：没有它们，读者只能看到改完的结果，看不到改之前长什么样。

---

## 执行交接

这份计划适合两种执行方式：

1. **人工主导**：你按 Task 1 生成清单，再逐页核对；我只做代码和统计检查。
2. **同会话执行**：我在当前会话完成导出工具，再逐步等你确认 20 条人工判断。

Day11 的核心不是再调检索，而是拿到“引用是否真的能支撑结论”的第一手证据。

---

## 附：定位失败的四步法（可照做）

这一节是给"下次又冒出一条 FAIL"时用的。核心是一句话：
**按"页码 → 窗口 → 判因 → 读图"的顺序查，查到哪层停在哪层。**
顺序不能反，反过来会把自己带偏（第一版就把 C18 误判成"这页没这段内容"，
实际是截断挡住了）。

### 第 0 步：先分类，别急着看原文

一条 FAIL 落到哪一类，决定了后面查什么、改哪段代码：

| 现象 | 类别 | 该动的地方 |
| --- | --- | --- |
| 引文内容在页面上找不到 | FAIL-PAGE | `parse.py` 页码基准 |
| 引文在页上，但关键句不在引文里 | A 类 · 窗口 | `_excerpt` 的选行/扩窗 |
| 部件名在整块原文里都没有 | C 类 · 判因 | `self_check` 的相关性校验 |
| 图纸描述与图矛盾 | FAIL-FIGURE | VLM prompt（喂图注/Ref. 表） |

差一个字的差别：**"引文里没有"和"整块里没有"是两件事**。
前者改窗口能救，后者改窗口救不了——这是本轮最重要的区分。

### 第 1 步：查页码（最底层，先排掉）

```powershell
uv run python scripts/cite_check.py C06
# 看 ① 段的"引文窗口命中 x/y"
```

- 命中率 ≥50% → 页码没问题，往第 2 步走；
- 命中率很低 → 先怀疑页码/文档，不要动摘录逻辑。

原理：把引文按 8 个字一段切开，逐段到 PDF 页面正文里找。抽取换行会把一句话
打散，所以不能整句比对；8 字窗口能容忍错行，又短到不会假命中。

### 第 2 步：查窗口（引文是怎么来的）

```powershell
# 看 ② 段：是不是和"当前代码重算"一致
```

三种结果，三种处理：

| 结果 | 含义 | 处理 |
| --- | --- | --- |
| 与重算一致 | 就是 `_excerpt` 选的窗口 | 进第 3 步看它为什么选错 |
| 与重算不一致 | 清单是旧代码/旧参数跑的 | **先重跑导出脚本**，再判这条 |
| 整块都在引文里 | 根本没截断 | 与长度无关，直接进第 3 步 |

这一步能挡掉一类白费功夫：拿几天前的旧清单去调今天的代码，调半天调不出变化。

### 第 3 步：查判因（这一块到底在讲什么）

```powershell
# 看 ③ 段：每个概念标了 ✔引文内 / ✘窗口外 / ✘整块无 / ·状态词
```

判据不是"引文里有没有词"，而是**整块里有没有这个部件的名字**：

- `✔引文内` → 被覆盖了，这条线索干净；
- `✘窗口外` → 窗口开错，A 类。看命中的行落在块的哪个位置，
  是最高的分给了错行，还是预算用完了走不到；
- `✘整块无` → 这块讲的是别的事，C 类。**改摘录一定救不回来**，
  要改的是"为什么把这块当证据"；
- `·状态词` → "失效/干涸/不当/松动/堵塞"这类**结论词**，手册本来就不写，
  缺席是常态，不能当证据缺失。

**为什么必须把状态词单独拎出来**：本工具第一版把它们混在一起，
于是 C16/C17（G60/G64 模式定义）被报成"疑似 C 类，
因为整块里没有'模式/设置/不当'"——可那两块讲的正是 G60/G64，
是**判对了却被告知判错**。手册写的是"部件 + 参数 + 限值"，
从不写"某某失效了"。所以只有**部件名词**缺席才算 C 类。

`cite_check.py` 还顺手打印「旁证」：缺的部件词在哪些块里出现过。
这是换块/改检索的线索，省得手动翻 1956 个块。

**这一步必须留一个例外口子**：缺的词可能是上位概念。
C01 缺"油冷却器"，但引文给了元件出口温度限值（100/109/120℃）——
这是"该看哪个指标"的答案，人判 PASS-FORMAT。机器只会报"疑似 C 类"，
所以结论永远要人复核。

**还有一条要自己盯**：工具的"疑似"只是提示。C06 会同时报 A 类和 C 类
（缺"传感器"、又有 4 行没进引文），但实际上真正的原因是 A 类——
手册这块讲的是"屏幕能显示哪些压力读数"，本来就不会出现"传感器"这个词。
两个嫌疑同时出现时，看哪一边能解释"为什么这段被选作证据"。

### 第 4 步：查图（只有 figure 块）

```powershell
# 清单里该行 block_type=figure
# 开 data/figure_cache/<doc>/p<页>_*.png，再开整页渲染图对照
```

判据要卡死一条：**与图矛盾 = FAIL-FIGURE；描述不完整 = 不算图错**。

- C07 把 S3 急停按钮说成"左侧门板"、ICD 干燥机说成"储气罐" → 矛盾，FAIL-FIGURE；
- C10 只记"凹检测"漏"凸检测" → 不完整，不判图错，判因错。

这条线不划清，会把"判因错"记成"模型读图能力差"，下次去换更大的 VLM 也没用。

### 一条命令的最小闭环

```powershell
uv run python scripts/cite_check.py C06              # 四段检查
uv run python scripts/cite_check.py C06 --full       # 顺便看整块原文
uv run python scripts/cite_check.py C13 --quote "…"  # 验证"换个引文能不能救"
uv run python scripts/cite_check.py --chunk "GA55_user_manual:p30:table:49" --cause "油冷却器散热不良"
```

最后那个 `--quote` 是最有用的一招：改完 `_excerpt` 之前，先把"理想引文"贴进去，
确认它确实能覆盖关键证据——否则改完才发现那个词整块里根本没有，白改一轮。
验证 C06 时就用这招确认过 `The actual outlet pressure` 确实在块里、
只是没进窗口，这才敢断定"是扩窗问题不是检索问题"。

`--chunk` 则用于**清单还没生成**的时候：直接给块 ID，配合 `--cause` 就能查
"这块配这个原因合不合格"，不必先跑 14 分钟的导出脚本。

### 决策树（贴在墙上用）

```text
一条 FAIL
├─ ① 页码命中率 <50%？────────── 是 → 查 parse.py 页码基准（FAIL-PAGE）
├─ 引文 == 整块开头？─────────── 是 → 按字符位置截断（最原始的 bug，直接改 _excerpt）
├─ ② 与当前代码重算不一致？──── 是 → 清单过期，重跑导出脚本，别调代码
├─ ③ 部件词在整块里？
│   ├─ 有，但没进引文 ───────→ A 类：调窗口中心 / 列表型块分配预算
│   └─ 没有 ─────────────────→ C 类：整块讲的是别的事
│        └─ 但缺的是上位概念？ → 人判仍可能 PASS-FORMAT（如 C01 温度限值）
└─ figure 块
    ├─ 与图矛盾 ─────────────→ FAIL-FIGURE：喂图注/Ref. 表进 VLM prompt
    └─ 只是不完整 ───────────→ 不算图错，回到判因
```

### 本工具自己的两个坑（写的时候踩的，别重犯）

1. **大小写不归一化** → C04 的块里明明有 `Oilfilterlifetime`，
   却因为比对串是 `oil filter` 而报"整块里没有"。手册是英文，
   `norm()` 必须 `.lower()`。
2. **把结论词当部件词** → 见第 3 步，C16/C17 被误报。
   现在 `_STATE` 单独收容"失效/干涸/不当/堵塞/松动…"，
   它们缺席时只打印一行提示，不参与"疑似 C 类"的判定。

另外，工具报的是**线索**。20 条全跑一遍的真实结果是：
C12/C15/C16/C17/C18/C19 报"线索干净"（它们的失败原因只有人能看出来，
比如 C16 只给了定义、没给"设错会怎样"），C02/C07/C10 走 figure 分支提示开图，
其余按 A/C 嫌疑分开。**它负责缩小范围，不负责下结论。**

