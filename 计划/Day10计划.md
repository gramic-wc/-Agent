# Day 10 计划 · 1.5 小时（2026-12-02，字面命中）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development
> when handing this to subagents, or superpowers:executing-plans when running it inline.
> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让型号和故障码的字面命中可验证、可回归，同时不破坏 Day9 已通过的手册引用策略和 W1 检索。

**Architecture:** 保留现有 dense + BM25 + RRF + rerank 主链，只在稀疏检索旁增加“精确字符串候选”通道。型号和故障码先按原文进行字面匹配，再进入统一融合；历史工单继续走 `search_cases`，不能用手册索引冒充工单命中。

**Tech Stack:** Python 3.11+、jieba、BM25、Qdrant、LangGraph、Pydantic、unittest。

**Spec:** [学习计划.md](学习计划.md) 的 Day10 目标。

## 全局约束

- 只改检索层和测试、指标文档，不改 VLM、解析、切块、Qdrant 数据。
- `DENSE_K=60`、`SPARSE_K=30`、`RERANK_K=60`、RRF 参数保持不变；Day10 只验证精确字符串路径。
- 不重建索引；当前 `chunks.jsonl` 和 Qdrant 必须保持 `1956 == 1956`。
- Day9 的 `manual_citation_coverage`、三场景作业卡和 W1 结果不能回退。
- `E-201`、`ALM 2021`、`E-305` 只存在于历史工单，不属于手册索引；手册命中测试不得把它们当作手册缺失。

## 0. 当前基线（2026-12-01 已测）

### 0.1 手册索引的正文精确命中

正文命中定义：`search_manual(q, top_k=3)` 的返回结果中，至少有一条 `text` 包含原始查询字符串（不区分大小写）。

| query | 当前正文 exact top3 | 元数据情况 | 判定 |
| --- | --- | --- | --- |
| `GA55` | 2/3 | 正文存在 | 按正文 exact 验收 |
| `VMC850` | 0/3 | 1452 个 chunk 的 `doc_title/device_model` 含 VMC850，正文 0 条 | 不按正文 exact 验收，改用 `device_model` 过滤 |
| `YE3-160M` | 3/3 | 正文存在 | 按正文 exact 验收 |

`VMC850` 是一个明确的数据事实：它可以作为设备型号被过滤到 VMC850 手册，但当前手册正文没有逐页写“VMC850”。所以“返回页面的 text 必须含 VMC850”是不可能满足的条件，不能拿它判断 BM25 失败。

当前 `_tokens("GA55报E-201，ALM 2021；YE3-160M")` 会拆出：

```text
ga55, 报, e, -, 201, ，alm, 2021, /, ye3, -, 160m
```

`e-201` 和 `ye3-160m` 没有作为完整术语保留，这是 Day10 要修的确定问题。

### 0.2 历史工单的故障码命中

`search_cases(q, top_k=3)` 当前结果：

| query | exact top3 | 结果 |
| --- | --- | --- |
| `E-201` | 3/3 | 通过 |
| `ALM 2021` | 3/3 | 通过 |
| `E-305` | 3/3 | 通过 |

因此 Day10 不把这三个 query 误判为 BM25 失败；它们应从工单路径验收。

注意：`search_cases()` 在 [`tools.py`](https://github.com/gramic-wc/-Agent/blob/main/src/eqagent/agent/tools.py#L58)
里有自己的 jieba 分词，不走 `hybrid._tokens()`。这三个工单 query 当前已经通过，
Day10 不改 `search_cases()`，避免把两个不同检索路径混在一起。

### 0.3 当前异常现象

`sparse` 的 top30 中：

- `VMC850` 的正文精确字符串命中为 0；
- `YE3-160M` 的精确字符串命中为 0；
- `GA55` 为 2 条。

`YE3-160M` 说明“只改 jieba 分词”不一定能把精确页拉进 top5，需要精确候选通道；`VMC850` 则必须走设备元数据验收，不能混进正文 exact 指标。

---

## 0.4 零基础执行手册

这一节不要求你先懂代码。先把名词和工作方式讲清楚，再进入 Task 1。

### 0.4.1 你必须知道的几个词

| 名词 | 大白话 | 在本项目里对应什么 |
| --- | --- | --- |
| token | 检索时切出来的最小文字单位 | `GA55` 是一个 token，`E-201` 也应是一个 token |
| jieba | 中文分词工具 | 把“排气温度高”切成可检索的词 |
| BM25 | 按字面重合打分的检索方法 | 擅长 `GA55`、`E-201`、`ALM 2021` 这类字符串 |
| dense | 向量检索 | 擅长“意思相近”，但不擅长精确编号 |
| sparse | 稀疏/关键词检索 | 本项目里就是 BM25 这一路 |
| RRF | 把 dense 和 sparse 的排名合成一份 | 两路都靠前的结果分数更高 |
| rerank | 对候选重新精细排序 | 只重排已经进入候选池的内容 |
| exact | 正文精确字符串候选 | 本文新增的小通道：只有 `text` 包含完整字符串才命中；设备型号元数据另走 `device_model` 过滤 |
| top_k | 最终返回多少条 | `top_k=3` 就是只看返回的前 3 条 |
| unit test | 自动检查某条规则有没有被破坏 | `tests/test_*.py` |
| TDD | 先写测试看它失败，再写代码让它通过 | Day10 禁止先改代码再补测试 |

最重要的区分：

```text
BM25：把所有结果按关键词分数排序
exact：只问“哪一块原文真的包含 GA55/E-201/YE3-160M”
rerank：最后再判断这些候选与问题是否相关
```

所以 Day10 不是“随便调大 top_k”，而是让精确字符串先被发现，再交给后面的排序流程。

### 0.4.2 开做前的工作方式

所有命令都在项目根目录执行：

```powershell
cd "D:\pi 工作文件夹\项目学习"
git status --short
uv run python -m unittest discover -s tests -v
```

预期：

- `git status --short` 里不应出现你还没确认过的 `hybrid.py` 或测试文件改动；其他无关文档改动不要删除、不要回滚。
- 测试最后显示 `Ran 13 tests ... OK`。
- 如果测试不是 13 项或出现失败，先停止，不要开始改代码。

你主要会碰四个地方：

| 文件 | 你要做什么 | 不该做什么 |
| --- | --- | --- |
| `src/eqagent/retrieve/hybrid.py` | 改 token 和精确候选 | 不改 Qdrant、embedding、VLM |
| `tests/test_literal_tokens.py` | 新增自动测试 | 不把真实 API key 写进测试 |
| `计划/Day10任务资料/1. 字面命中复测.md` | 保存实际命令输出 | 不手填猜测数字 |
| `docs/metrics.md` | 记录改前、改后和是否回退 | 不只写“感觉变好了” |

### 0.4.3 怎么读一个检索结果

`search_manual()` 返回的是字典列表。每条最重要的字段：

```text
doc_id       文档名
page         页码
block_type   text / table / figure
score        当前排序分数
text         这一块实际文本
```

Day10 只看一个核心问题：

```text
query 的原文是否真的出现在某条返回结果的 text 里？
```

例如：

```text
query = "YE3-160M"
返回 text = "YE3-160M 轴承说明"      -> 正文 exact 命中
返回 text = "电机轴承温度限值说明"  -> 语义相关，但不是正文 exact 命中
```

### 0.4.4 TDD 的固定顺序

每个任务都按下面顺序：

1. 写一个会自动失败的测试；
2. 亲手运行它，确认失败原因正确；
3. 写最少代码让它通过；
4. 再运行测试，确认转绿；
5. 跑全部旧测试，确认没有破坏 Day9；
6. 记录结果并提交。

如果测试第一次运行就是绿的，说明测试没有测到新行为，不能继续。

### 0.4.5 每一步遇到错误怎么看

| 看到什么 | 通常原因 | 先做什么 |
| --- | --- | --- |
| `SyntaxError` | 引号、括号、全角标点写错 | 看报错最后一行指出的文件和行号 |
| `ModuleNotFoundError` | 命令不在项目根目录或依赖未安装 | 重新 `cd`，再执行 `uv run ...` |
| `AttributeError: _exact` | 测试先写了，但实现还没写 | 这是预期的红灯，继续 Task 2 |
| `Ran 0 tests` | 测试文件名或类名不符合发现规则 | 文件名必须是 `test_*.py`，类必须继承 `unittest.TestCase` |
| 返回结果里没有 exact | 文档本身没有这个字符串，或候选未进入 RRF | 先检查数据源，再检查 `_exact`，不要先调大 top_k |
| Qdrant 退出时出现 `ImportError` | 本地 Qdrant 客户端关闭阶段噪音 | 如果 JSON 已完整输出且退出码为 0，先记录，不要重跑全库 |

### 0.4.6 90 分钟安排

| 时间 | 做什么 | 产出 |
| --- | --- | --- |
| 0:00-0:10 | 跑门禁、读当前结果 | 知道当前测试和 Git 状态 |
| 0:10-0:30 | Task 1：token 失败测试 + 修复 | 完整保留型号/故障码 |
| 0:30-0:55 | Task 2：精确候选测试 + 实现 | `_exact()` 通过测试 |
| 0:55-1:10 | Task 3：真实检索复测 | 改后数字 |
| 1:10-1:20 | Task 4：W1/Day9/索引回归 | 不退化证据 |
| 1:20-1:30 | Task 5：记录、检查、提交 | 可复现的 Day10 结果 |

### 0.4.7 卡住时应该提供什么

不要只说“报错了”。把下面四项发给我：

```text
1. 你运行的完整命令
2. 终端最后 20 行原文
3. 你当前改的是哪个文件
4. 你期望发生什么，实际发生了什么
```

有了这四项，才能判断是代码问题、命令路径问题、测试写法问题，还是数据本身不存在。

---

## Task 1: 固定字面命中的回归测试

**Files:**
- Create: `tests/test_literal_tokens.py`
- Modify: `src/eqagent/retrieve/hybrid.py:61`

**Interfaces:**
- Consumes: `hybrid._tokens(text) -> list[str]`
- Produces: `_tokens` 保留完整型号/故障码 token，供 BM25 和精确候选共用。

- [ ] **Step 1: 写失败测试**

```python
from __future__ import annotations

import unittest

from eqagent.retrieve.hybrid import _tokens


class LiteralTokenTests(unittest.TestCase):
    def test_preserves_model_and_alarm_code_tokens(self):
        text = "GA55报E-201，ALM 2021；YE3-160M"
        tokens = _tokens(text)

        self.assertIn("ga55", tokens)
        self.assertIn("e-201", tokens)
        self.assertIn("alm", tokens)
        self.assertIn("2021", tokens)
        self.assertIn("ye3-160m", tokens)

    def test_preserves_decimal_measurement(self):
        self.assertIn("0.15", _tokens("油压只有0.15MPa"))


if __name__ == "__main__":
    unittest.main()
```

- [ ] **Step 2: 运行测试，确认红灯**

```powershell
uv run python -m unittest discover -s tests -p "test_literal_tokens.py" -v
```

预期：失败在 `e-201` 或 `ye3-160m`，因为当前 `jieba.lcut` 把它们拆开；不是导入错误。

- [ ] **Step 3: 实现最小正则补充**

在 [hybrid.py](https://github.com/gramic-wc/-Agent/blob/main/src/eqagent/retrieve/hybrid.py#L15) 增加 `re` 导入和：

```python
_LITERAL_TERM = re.compile(
    r"[a-z]+[-_/]?\d+[a-z0-9._/-]*|\d+(?:\.\d+)?",
    re.IGNORECASE,
)
```

把 `_tokens` 改为：

```python
def _tokens(text: str) -> list[str]:
    lowered = (text or "").lower()
    base = [t for t in jieba.lcut(lowered) if t.strip()]
    literal = _LITERAL_TERM.findall(lowered)
    return list(dict.fromkeys([*base, *literal]))
```

不要删除 jieba 分词，因为中文语义检索仍然依赖它；正则只负责保留完整型号/故障码。

- [ ] **Step 4: 运行测试，确认绿灯**

```powershell
uv run python -m unittest discover -s tests -p "test_literal_tokens.py" -v
uv run python -m unittest discover -s tests -v
```

预期：字面 token 测试通过，Day9 的 7 个引用策略测试也全部通过。

- [ ] **Step 5: 单独检查 token 输出**

```powershell
uv run python -c "from eqagent.retrieve.hybrid import _tokens; print(_tokens('GA55报E-201，ALM 2021；YE3-160M'))"
```

预期包含 `e-201`、`ye3-160m`、`2021`。

- [ ] **Step 6: 提交这一小步**

```powershell
git add tests/test_literal_tokens.py src/eqagent/retrieve/hybrid.py
git commit -m "test(retrieve): preserve literal model and alarm tokens"
```

---

## Task 2: 增加精确字符串候选通道

**Files:**
- Modify: `src/eqagent/retrieve/hybrid.py:24`
- Modify: `src/eqagent/retrieve/hybrid.py:114`
- Modify: `src/eqagent/retrieve/hybrid.py:135`
- Test: `tests/test_literal_tokens.py`

**Interfaces:**
- Consumes: `_LITERAL_TERM.findall(query.lower())`
- Produces: `Retriever._exact(query, top_k, device_model, block_types) -> list[Hit]`
- Produces: `Retriever.search(...)` 的候选池包含 `dense + sparse + exact` 三路结果。

- [ ] **Step 1: 为精确候选写失败测试**

在 `tests/test_literal_tokens.py` 增加：

```python
import json
import tempfile
import unittest
from pathlib import Path

from eqagent.retrieve.hybrid import Retriever


class ExactCandidateTests(unittest.TestCase):
    def test_exact_returns_manual_page_containing_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "chunks.jsonl"
            rows = [
                {
                    "chunk_id": "vmc:p2:text:1",
                    "doc_id": "VMC850_manual",
                    "doc_title": "VMC850_manual",
                    "device_model": "VMC850",
                    "page": 2,
                    "block_type": "text",
                    "text": "VMC850 换刀逻辑说明",
                },
                {
                    "chunk_id": "ga55:p2:text:1",
                    "doc_id": "GA55_manual",
                    "doc_title": "GA55_manual",
                    "device_model": "GA55",
                    "page": 2,
                    "block_type": "text",
                    "text": "GA55 温度说明",
                },
            ]
            path.write_text(
                "\n".join(json.dumps(row, ensure_ascii=False) for row in rows),
                encoding="utf-8",
            )
            retriever = Retriever(path)
            hits = retriever._exact("VMC850", 5, "VMC850", None)
            self.assertEqual([hit.chunk_id for hit in hits], ["vmc:p2:text:1"])
```

这个测试只使用临时文件，不连接 Qdrant 或网络。同一个测试类还必须覆盖：

- 只有元数据含 `VMC850`、正文不含时，`_exact` 返回空；
- rerank 排除了 exact 候选时，最终 `search()` 仍保留 exact 候选。

- [ ] **Step 2: 运行测试确认失败**

```powershell
uv run python -m unittest discover -s tests -p "test_literal_tokens.py" -v
```

预期：`Retriever` 还没有 `_exact`，测试以 `AttributeError` 失败。

- [ ] **Step 3: 实现精确候选**

在 `Retriever` 中增加：

```python
def _exact(
    self,
    query: str,
    top_k: int,
    device_model: str | None,
    block_types: list[str] | None,
) -> list[Hit]:
    terms = set(_LITERAL_TERM.findall((query or "").lower()))
    if not terms:
        return []

    out: list[Hit] = []
    for cid, row in self.by_id.items():
        if device_model and row.get("device_model") != device_model:
            continue
        if block_types and row.get("block_type") not in block_types:
            continue
        text = (row.get("text") or "").lower()
        if not any(term in text for term in terms):
            continue
        out.append(Hit(cid, row.get("text", ""), row, 0.0, "exact"))
        if len(out) >= top_k:
            break
    return out
```

在 `search()` 中增加：

```python
exact = self._exact(query, SPARSE_K, device_model, block_types)
```

并把融合循环改为：

```python
for hits in (dense, sparse, exact):
    for rank, hit in enumerate(hits):
        weight = 1.0 / (RRF_K + rank + 1)
        fused[hit.chunk_id] = fused.get(hit.chunk_id, 0.0) + weight
        pool.setdefault(hit.chunk_id, hit)
```

精确候选进入 RRF 后，还要防止 rerank 把它完全丢掉。`search()` 的返回段使用：

```python
exact_ids = {hit.chunk_id for hit in exact}
if exact_ids:
    exact_hits = [hit for hit in out if hit.chunk_id in exact_ids]
    if exact_hits:
        out = exact_hits + [hit for hit in out if hit.chunk_id not in exact_ids]
    else:
        out = exact[:1] + out
return out[:top_k]
```

这段代码保证：只要 exact 通道找到了候选，它在最终 top_k 的首位；已经有多个 exact 候选时，它们整体排在非 exact 候选前面；rerank 返回其他结果或返回空列表都成立。不要用调大 `DENSE_K` 或 `RERANK_K` 替代这条规则。

- [ ] **Step 4: 运行单元测试**

```powershell
uv run python -m unittest discover -s tests -p "test_literal_tokens.py" -v
uv run python -m unittest discover -s tests -v
```

预期：全部通过。测试必须同时证明：

- 正文包含 `VMC850` 时，`_exact` 返回该块；
- 只有 `doc_title/device_model` 含 `VMC850`、正文不含时，`_exact` 返回空列表；
- rerank 没有选择精确候选时，`search()` 仍把 exact 候选放首位；
- rerank 返回空列表时，`search()` 也把 exact 候选放首位。
- 多个 exact 候选都已进入结果时，它们整体排在非 exact 候选前面。

- [ ] **Step 5: 运行真实候选诊断**

```powershell
uv run python -c "from eqagent.retrieve.hybrid import SPARSE_K,get_retriever; r=get_retriever(); [print(q, [h.chunk_id for h in r._exact(q,SPARSE_K,None,None)[:5]]) for q in ['GA55','YE3-160M','VMC850']]"
```

预期：`GA55`、`YE3-160M` 能列出正文包含字符串的候选块；`VMC850` 返回空列表是当前数据的正确结果，不要为了让它非空去扫描元数据。

- [ ] **Step 6: 提交这一小步**

```powershell
git add src/eqagent/retrieve/hybrid.py tests/test_literal_tokens.py
git commit -m "feat(retrieve): add exact literal candidate path"
```

---

## Task 3: 跑字面命中验收并记录数字

**Files:**
- Create: `计划/Day10任务资料/1. 字面命中复测.md`
- Modify: `docs/metrics.md`

**Interfaces:**
- Consumes: `search_manual`, `search_cases`, final `Retriever.search`.
- Produces: Day10 改前/改后数字和失败原因记录。

- [ ] **Step 1: 跑手册精确命中**

先建立今天的资料目录：

```powershell
New-Item -ItemType Directory -Force "计划\Day10任务资料"
```

然后运行：

```powershell
uv run python -c "from eqagent.agent.tools import search_manual; qs=['GA55','YE3-160M']; [print(q,*[(h['doc_id'],'p'+str(h['page']),q.lower() in (h.get('text') or '').lower()) for h in search_manual(q,top_k=3)],sep='\n  ') for q in qs]"
```

记录两条正文 exact query 的 top3、精确命中数量和命中页。再单独验证 VMC850 元数据：

```powershell
uv run python -c "from eqagent.agent.tools import search_manual; hs=search_manual('VMC850',device_model='VMC850',top_k=3); print([(h['doc_id'],h['device_model'],h['page']) for h in hs]); print('metadata_ok=',all(h['device_model']=='VMC850' for h in hs))"
```

- [ ] **Step 2: 跑工单故障码精确命中**

```powershell
uv run python -c "from eqagent.agent.tools import search_cases; qs=['E-201','ALM 2021','E-305']; [print(q,*[(r['case_id'],r['alarm_code']) for r in search_cases(q,top_k=3)],sep='\n  ') for q in qs]"
```

验收线：三条都是 `3/3`，且 `alarm_code` 与 query 完全一致。

- [ ] **Step 3: 写 Day10 复测表**

把 Step 1 和 Step 2 的真实 stdout 原样追加到复测文件；不要手写猜测值。文件中的验收表固定为：

```markdown
| 检查项 | 改前 | 合格线 |
| --- | --- | --- |
| 手册 `GA55` 正文 exact top3 | 2/3 | 至少 1 条 text 含原字符串 |
| 手册 `VMC850` 元数据过滤 | top3 均为 VMC850 | `metadata_ok=True` |
| 手册 `YE3-160M` 正文 exact top3 | 3/3 | 至少 1 条 text 含原字符串 |
| 工单 `E-201` exact top3 | 3/3 | 3/3 且 alarm_code 完全一致 |
| 工单 `ALM 2021` exact top3 | 3/3 | 3/3 且 alarm_code 完全一致 |
| 工单 `E-305` exact top3 | 3/3 | 3/3 且 alarm_code 完全一致 |
```

- [ ] **Step 4: 记录到 metrics**

在 `docs/metrics.md` 追加 Day10 行，必须包含：

- 改前/改后正文 exact 两项，以及 VMC850 元数据过滤结果；
- 工单三项仍为 3/3；
- `_tokens` 修复前后；
- W1 和索引是否保持。

- [ ] **Step 5: 提交文档**

```powershell
git add "计划/Day10任务资料/1. 字面命中复测.md" docs/metrics.md
git commit -m "docs(day10): record literal match retrieval results"
```

---

## Task 4: 回归 W1 和索引

**Files:**
- Modify: `docs/metrics.md` only if numbers changed.

**Interfaces:**
- Consumes: Day9 基线：术语 8/8、口语 8/8、图纸 3/3、索引 1956==1956。
- Produces: Day10 回归结论。

- [ ] **Step 1: 跑 W1 的术语和口语**

复用 [Day5计划.md](Day5计划.md) 的固定 query；不要改 query。

```powershell
uv run python scripts/search_debug.py "排气温度高 处理" --device GA55 --show 5
uv run python scripts/search_debug.py "VMC850换刀到一半停止，刀套未到位，报ALM 2021" --device VMC850 --show 5
```

- [ ] **Step 2: 跑索引自检**

```powershell
uv run python scripts/verify_day3.py 2>$null
```

必须保持：

- `1956 == 1956`
- 孤儿点 `0`
- 文本不一致 `0.0%`
- dense/RRF/rerank 候选数量不下降

- [ ] **Step 3: 跑 Day9 回归**

```powershell
uv run python -m unittest discover -s tests -v
uv run eq-ask "3号车间GA55运行20分钟后排气温度高跳机" --json
uv run eq-ask "VMC850换刀到一半停止，刀套未到位，报ALM 2021" --json
uv run eq-ask "YE3-160M电机前端轴承温度95℃并有焦味" --json
```

检查三个作业卡的 `manual_citation_coverage` 仍为 `1.0`。

- [ ] **Step 4: 记录并提交**

```powershell
git add docs/metrics.md
git commit -m "test(day10): verify literal matching without retrieval regression"
```

---

## Task 5: 收尾和交接

**Files:**
- Modify: `计划/学习计划.md`

- [ ] **Step 1: 写 Day10 一句话交接**

从 Task 3 和 Task 4 的原始输出抄写数字，写入 `计划/学习计划.md`：

```text
Day10 手册字面命中按三条手册 query 的 top3 精确命中判定；
Day10 工单故障码命中按 E-201、ALM 2021、E-305 的 top3 精确命中判定；
W1 是否保持 8/8、8/8、3/3；
索引是否保持 1956==1956、孤儿点 0、不一致 0.0%；
Day11 第一件事是逐条人工核对引用页与原文。
```

没有执行过的数字不写入；未测项留到执行时再记录，不能猜填。

- [ ] **Step 2: 最终验收**

| 检查项 | 合格线 |
| --- | --- |
| 完整 token | `e-201`、`ye3-160m` 保留 |
| 正文型号精确命中 | `GA55`、`YE3-160M` 的 top3 至少各有一条 text 含原字符串 |
| VMC850 元数据命中 | `device_model=VMC850` 的 top3 全部属于 VMC850 |
| 工单故障码精确命中 | `E-201`、`ALM 2021`、`E-305` 各 3/3 |
| Day9 引用策略 | `manual_citation_coverage=100%`，三场景不下降 |
| W1 | 术语 8/8、口语 8/8、图纸 3/3 |
| 索引 | 1956==1956、孤儿点 0、不一致 0.0% |
| 未重建 VLM/切块 | 是 |

- [ ] **Step 3: 提交并推送**

```powershell
git status --short
git add 计划/Day10计划.md 计划/学习计划.md docs/metrics.md tests/test_literal_tokens.py src/eqagent/retrieve/hybrid.py
git commit -m "feat(day10): add literal match retrieval and plan"
git push origin main
```

先看 `git status`，不要把 `.env`、临时日志或其他无关文件一起加入。
