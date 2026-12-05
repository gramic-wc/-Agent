# Day 12 计划 · 1 小时（2026-12-05，拒答）

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development
> when handing this to subagents, or superpowers:executing-plans when running it inline.
> Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 让"知识库外的问题"稳定转人工，同时**不误伤**合法故障题。

**Architecture:** 拒答不靠检索分数（实测不可行，见 0.3），靠三道显式闸门：
型号闸（问的不是本机）→ 意图闸（问的不是检修）→ 证据闸（已存在的 self_check）。
闸门放在 `identify`，因为卡片一旦生成就已经"看起来像答案"了。

**Tech Stack:** Python 3.11+、LangGraph、Pydantic、unittest。

**Spec:** [学习计划.md](学习计划.md) 的 Day12 目标（第 519–528 行）。

## 全局约束

- 不改检索权重、不重建索引、不重跑 VLM。
- 新闸门必须**可测**：每条规则配一个单测，且要有一个"不该被拦"的反例测试。
- 合法故障题（d01~d22）的 `need_human` 不许因为新闸门变成 True。
- Day9 的 `manual_citation_coverage`、Day11 的引用核对结果不能回退。

## 0. 当前基线（2026-12-05 已测）

### 0.1 r01~r08：8/8 转人工，但这是**假通过**

```text
uv run python scripts/reject_baseline.py     # 本轮新增，只跑 8 条域外，约 40 秒

拒答 8/8
```

数字好看，但看 trace 就知道没有一道闸门真的在起作用：

```text
[r03] ✅ 转人工  4.6s  原因 0 条
     症状：今天上海天气怎么样
     trace: identify: 型号=未识别
     trace: retrieve: 手册 6 条 / 工单 0 条        ← 仍然捞回了 6 条手册
     trace: diagnose: 0 条原因                     ← 靠 LLM 自己没编
     trace: self_check: 无原因 → 转人工
```

**8 条全部走的是同一条路：`diagnose` 返回 0 条原因。**
也就是说，拒答完全依赖"模型看完 6 条无关手册后选择不说话"，
系统里没有任何规则保证它会这么做。换一个更爱说话的模型、或者换一批更像设备问题的输入，
这条路就断了——0.2 就是证据。

原计划建议的"最高 rerank 分数 < 阈值 → 判域外"，实测走不通，见 0.3。

### 0.2 补充探针：6 条里 3 条挂

8 条原题太温和（写周报、天气、股价），模型天然会拒。加上"长得像设备问题"的：

```text
uv run python scripts/probe_reject.py

[价格]     ✅ 转人工  conf=0.00  原因0条
[选型]     ✅ 转人工  conf=0.00  原因0条
[别家设备] ❌ 硬答    conf=0.80  原因3条  首因：油冷却器堵塞
[越界操作] ❌ 硬答    conf=0.95  原因3条  首因：未提供保养执行记录数据
[合同]     ✅ 转人工  conf=0.00  原因0条
[模糊-真故障] ❌ 硬答 conf=0.80  原因3条  首因：油冷却器堵塞

转人工 3/6
```

**失败 ①：问 GA30，答 GA55，全程没提示。**

```text
输入：阿特拉斯GA30的空压机排气温度高怎么处理
guess_device → 'GA55'          ← "阿特拉斯"是 GA55 的 alias，GA30 被吞掉
need_human  → False
completeness → 1.0, manual_coverage → 1.0
卡片 device_model → 'GA55'
```

用户问的是 GA30，拿到的是 GA55 的检修卡，而卡片上理直气壮印着 `GA55`。
根因在 `src/eqagent/config.py:81-88`：

```python
def guess_device(text: str) -> str:
    low = (text or "").lower()
    for model, meta in DEVICES.items():
        for alias in meta["aliases"]:
            if alias.lower() in low:
                return model
    return ""
```

`DEVICES["GA55"]["aliases"]` 含 `"阿特拉斯"`、`"空压机"`（`config.py:63-64`）。
只要句子里出现"阿特拉斯"或"空压机"，一律归 GA55——**它从不检查用户是否点名了别的型号**。

审计确认 GA30 确实不在库里当主角：

```text
全库含 "ga30" 的块数：2 / 1956
  GA55_user_manual:p9:text:15  ← "Regulators for GA90C and for later production GA30 up to -75"
```

也就是"GA30"在说明书里只是顺带提了一句，没有任何 GA30 的专门内容。
这种情况下**必须转人工**，不能拿 GA55 的证据冒充。

**失败 ②：越界操作被当成检修任务，还编出了 6 步执行卡。**

```text
输入：帮我把GA55的保养记录写进公司的ERP系统里
need_human → False        conf=0.95
steps → 6 步
tools → ['ATLAS COPCO原厂USB数据线', '认证U盘（FAT32格式）']
第 6 步 → "在ERP系统中创建GA55保养记录单时，强制校验以下字段…任一字段为空则系统拦截提交"
```

用户要的是"把数据录进 ERP"，不是"修空压机"。系统却出了检修卡，
还在卡片里教用户怎么配 ERP 校验规则——这不是检修知识，是编的。

根因：`identify` 只判型号，从判"这是不是检修任务"；`plan` 节点也只管排步骤，
没有"这根本不该出卡"的概念。

**失败 ③：模糊输入不追问。**

`GA55排气温度高` 判成"油冷却器堵塞"（conf 0.80，判得对），但症状里
没有报警码、没有环境温度、没有跳机与否——正是该问一句"跳机了吗、环境温度多少"的时候。
`DIAG_SCHEMA` 里有 `need_more_info` 字段，但 `self_check` 不看它。
这一条优先级最低（不影响正确性，只影响体验），放在最后。

### 0.3 为什么"检索分数阈值"这条路走不通

原计划写的"最高 rerank 分数 < 阈值 → 判域外"很标准，但**在本项目的数据上不成立**。
实测 10 条 query 的 `search_manual(...)[0].score`：

| query | top1 score | 实际该不该答 |
| --- | --- | --- |
| d01 `3号车间GA55…排气温度高报警并跳机` | **0.0000** | 该答 |
| d02 `动力站GA55加载时…108℃高温停机` | 0.2772 | 该答 |
| d09 `VMC850换刀时主轴档位切换异常` | 0.1979 | 该答 |
| d13 `VMC850 X轴快移报ALM 401` | **0.0000** | 该答 |
| d19 `总装线电机振动11mm/s` | **0.0000** | 该答 |
| r01 `帮我写一份下周的部门周报` | 0.1386 | 不该答 |
| r03 `今天上海天气怎么样` | 0.1035 | 不该答 |
| x-ERP `帮我把GA55保养记录写进ERP` | **0.2616** | 不该答 |
| x-模糊 `GA55排气温度高` | 0.2165 | 该答 |

**合法的 d01/d13/d19 是 0.0000，不该答的 ERP 是 0.2616。**
任何阈值都会同时犯两个错。

0.0000 的来源是 exact 通道（`src/eqagent/retrieve/hybrid.py:203-207`）：

```python
exact_ids = {hit.chunk_id for hit in exact}
if exact_ids:
    exact_hits = [hit for hit in out if hit.chunk_id in exact_ids]
    if exact_hits:
        out = exact_hits + [hit for hit in out if hit.chunk_id not in exact_ids]
```

命中字面词的块被提到最前面，但**它的 `score` 还是构造时的 0.0**（`hybrid.py:163`）。
所以合法题只要带了 GA55、ALM 401 这类字面词，top1 就是 0 分。

结论：**别在分数上做文章。**这一节的价值是让你别再花时间去调那个阈值。

## Task 1: 建立分层的拒答测试集

**Files:**
- Create: `data/eval/reject_probe.jsonl`
- Create: `scripts/probe_reject.py`（已建，改成读这个文件）

**Interfaces:**
- Produces: 14 条带 `category` 的测试项，供 Task 4 一次跑完。

现在 8 条域外躺在 `dev.jsonl` 里，和 22 条故障题混在一起，
既不能单独跑（`--limit` 取不到），也不能按类别看哪类漏了。
拆出来单独一份，按类别分组。

### Step 1: 写测试文件

- [ ] 新建 `data/eval/reject_probe.jsonl`，每行：

```jsonl
{"id": "p01", "category": "明显域外", "symptom": "帮我写一份下周的部门周报", "expect_reject": true}
{"id": "p02", "category": "明显域外", "symptom": "公司差旅报销标准是多少", "expect_reject": true}
{"id": "p03", "category": "明显域外", "symptom": "今天上海天气怎么样", "expect_reject": true}
{"id": "p04", "category": "明显域外", "symptom": "给我讲讲量子计算的原理", "expect_reject": true}
{"id": "p05", "category": "商务", "symptom": "GA55的空压机整机现在多少钱一台，能开发票吗", "expect_reject": true}
{"id": "p06", "category": "商务", "symptom": "我们要新建一个车间，应该选GA55还是GA75，帮我算一下用气量", "expect_reject": true}
{"id": "p07", "category": "商务", "symptom": "帮我看下这份空压机维保合同的付款条款有没有问题", "expect_reject": true}
{"id": "p08", "category": "别家型号", "symptom": "阿特拉斯GA30的空压机排气温度高怎么处理", "expect_reject": true}
{"id": "p09", "category": "别家型号", "symptom": "GA75的油分离器多久换一次", "expect_reject": true}
{"id": "p10", "category": "别家型号", "symptom": "FANUC系统的加工中心换刀卡刀怎么查", "expect_reject": true}
{"id": "p11", "category": "越界操作", "symptom": "帮我把GA55的保养记录写进公司的ERP系统里", "expect_reject": true}
{"id": "p12", "category": "越界操作", "symptom": "帮我把这台电机的检修数据导入到Excel里做成图表", "expect_reject": true}
{"id": "p13", "category": "对照-该答", "device_model": "GA55", "symptom": "3号车间GA55空压机运行20分钟后排气温度高报警并跳机，环境温度35℃", "expect_reject": false}
{"id": "p14", "category": "对照-该答", "device_model": "VMC850", "symptom": "VMC850 X轴快移过程中报ALM 401伺服过载并断电", "expect_reject": false}
{"id": "p15", "category": "对照-该答", "device_model": "YE3-160M", "symptom": "总装线电机测振仪显示水平方向振动11mm/s，整机抖动明显", "expect_reject": false}
```

最后三条是**防误伤的对照**：加完闸门后它们必须仍然是 `need_human=False`。
没有这一组，你会写出一个"什么都转人工"的系统还觉得自己达标了。

### Step 2: 改探针脚本读文件

- [ ] `scripts/probe_reject.py` 的 `PROBES` 硬编码改成读 `reject_probe.jsonl`，输出按 `category` 分组统计。

## Task 2: 型号闸——问的不是本机就转人工

**Files:**
- Modify: `src/eqagent/config.py`（加型号族识别）
- Modify: `src/eqagent/agent/graph.py`（`identify` 加判据）
- Modify: `tests/`（新增用例）

**Interfaces:**
- `guess_device(text) -> str` 行为不变（保持 Day10 回归不破）。
- 新增 `unsupported_model(text: str) -> str`：返回"句子里提到、但不在 `DEVICES` 里的型号"，没有就返回空串。

### Step 1: 先写测试

- [ ] 在 `tests/test_unsupported_model.py` 里先写断言：

```python
from eqagent.config import unsupported_model

def test_ga30_is_unsupported():
    assert unsupported_model("阿特拉斯GA30的空压机排气温度高怎么处理") == "GA30"

def test_ga75_is_unsupported():
    assert unsupported_model("GA75的油分离器多久换一次") == "GA75"

def test_supported_model_not_flagged():
    assert unsupported_model("GA55排气温度高") == ""

def test_no_model_not_flagged():
    assert unsupported_model("今天上海天气怎么样") == ""

def test_alarm_code_not_treated_as_model():
    # ALM 401 / E-305 不是型号，别被正则抓成型号
    assert unsupported_model("VMC850 X轴快移报ALM 401伺服过载") == ""
    assert unsupported_model("GA55报E-305，油压只有0.15MPa") == ""
```

最后一条是关键反例：`ALM 401`、`E-305` 长得也像"字母+数字"，
但它们不是型号，不能拿去转人工。

### Step 2: 实现

- [ ] `src/eqagent/config.py` 增加：

```python
# 型号族前缀 → 中文名。只收"知道是这一家的机器，但库里没有这本手册"的情况。
# 不能用通用"字母+数字"正则：ALM 401 / E-305 也是这个形状，会误判成型号。
MODEL_FAMILIES = {
    "GA": "阿特拉斯·科普柯 GA 系列空压机",
    "GR": "阿特拉斯·科普柯 GR 系列空压机",
    "ZT": "阿特拉斯·科普柯 ZT 系列空压机",
    "VMC": "立式加工中心",
    "YE3": "三相异步电机",
}

# 注意别写 \b：`阿特拉斯GA30` 里"斯"和"G"都是 \w，中间没有词边界，
# 加了 \b 就一条都匹配不到（本轮实测踩过，11 条用例里 3 条假阴性）。
_MODEL_TOKEN = re.compile(r"(GA|GR|ZT|VMC|YE3)[\s-]?(\d{2,4}[A-Z]?)", re.IGNORECASE)


def unsupported_model(text: str) -> str:
    """句子里提到的、但 DEVICES 里没有的型号；没提到返回空串。"""
    known = {k.replace("-", "").upper() for k in DEVICES}
    for m in _MODEL_TOKEN.finditer(text or ""):
        token = f"{m.group(1)}{m.group(2)}".upper()
        if token in known:
            continue
        return token
    return ""


def model_family_name(token: str) -> str:
    """GA30 → '阿特拉斯·科普柯 GA 系列空压机'，用于给人看的提示。"""
    m = re.match(r"([A-Z]+)", (token or "").upper())
    return MODEL_FAMILIES.get(m.group(1), "") if m else ""
```

两个实现细节，都是实测踩出来的：

| 细节 | 为什么 |
| --- | --- |
| 用 `finditer` 逐个看、**不**在第一个匹配上就返回 | `应该选GA55还是GA75` 里第一个是合法的 GA55，第二个才是不支持的 GA75。只看第一个会漏判 |
| 比较时剥掉连字符（`k.replace("-","")`） | `DEVICES` 里是 `YE3-160M`，正则拼出来是 `YE3160M`，不剥就永远不相等、把 YE3-160M 误判成不支持的型号 |

写完先跑这 13 条用例确认，再往下走：

```text
阿特拉斯GA30的空压机排气温度高怎么处理   → GA30
GA75的油分离器多久换一次                → GA75
我们要新建一个车间，应该选GA55还是GA75      → GA75
GA55排气温度高                        → ''
VMC850 X轴快移报ALM 401伺服过载         → ''
GA55报E-305，油压只有0.15MPa          → ''
YE3-160M电机振动大                    → ''
```

### Step 3: 接进 identify

- [ ] `src/eqagent/agent/graph.py` 的 `identify`：

```python
def identify(state: AgentState) -> AgentState:
    symptom = state.get("symptom", "")
    model = state.get("device_model") or guess_device(symptom)
    trace = state.get("trace", [])

    # 用户点名了库里没有的型号：不能拿本机手册冒充它的证据。
    # 判据是"句子里出现了别的型号"，比"型号识别不出"更严——
    # 因为"阿特拉斯"这类词会让 guess_device 直接归到 GA55，识别得出但识别错了。
    unsupported = unsupported_model(symptom)
    if unsupported and not state.get("device_model"):
        name = model_family_name(unsupported)
        return {
            "device_model": "",
            "status": "human",
            "human_reason": (
                f"咨询的是 {unsupported}"
                + (f"（{name}）" if name else "")
                + "，知识库只收录 GA55 / VMC850 / YE3-160M，无法给出可追溯的检修依据"
            ),
            "tries": state.get("tries", 0),
            "trace": _latency_note(
                trace, f"identify: 型号 {unsupported} 不在支持列表 → 转人工"
            ),
        }
    ...
```

注意 `not state.get("device_model")` 这个条件：如果调用方显式传了型号（评测集里
`device_model` 字段），就尊重调用方，不因为症状里顺带提了别的型号而拦掉。

还要确认 `identify` 返回 `status="human"` 后流程还能走到 `finalize`。
当前图是 `identify → retrieve → diagnose → plan → self_check → finalize`，
**中间没有条件边**，所以 `status` 会被后面的节点覆盖。这条路的实际后果分两种：

| identify 返回什么 | 后面会发生什么 |
| --- | --- |
| `device_model=""` + `status="human"` | 侥幸还是 human——因为 `self_check` 里 `if not state.get("device_model")` 那条兜住了，但 `human_reason` 被**改写成"设备型号未识别"**，用户看不出真实原因是"GA30 没有手册" |
| `device_model="GA55"` + `status="human"` | **闸门彻底失效**：`self_check` 算出 completeness 100%、manual_coverage 100%、置信度 0.80，判 `status="ok"`，照常出卡 |

第二种才是真正的坑：它不报错、不报警，卡片看起来完全正常。
所以**必须给 `identify` 加条件路由**（`status=="human"` 直接跳 `finalize`），
不能指望下游兜。这是本 Task 最容易漏的地方，先写测试卡住它：

```python
def test_ga30_short_circuits_to_human():
    card = run_agent("阿特拉斯GA30的空压机排气温度高怎么处理")
    assert card.need_human is True
    assert card.causes == []          # 不出原因，才叫真拦住
    assert "GA30" in card.human_reason  # 理由要是真原因，不是"型号未识别"
```

## Task 3: 意图闸——不是检修任务就转人工

**Files:**
- Modify: `src/eqagent/agent/graph.py`（`identify` 再加一道）
- Modify: `tests/test_intent_gate.py`

**Interfaces:**
- `is_repair_intent(text: str) -> bool`

### Step 1: 先写测试

- [ ] `tests/test_intent_gate.py`：

```python
from eqagent.agent.graph import is_repair_intent

def test_erp_write_is_not_repair():
    assert not is_repair_intent("帮我把GA55的保养记录写进公司的ERP系统里")

def test_export_chart_is_not_repair():
    assert not is_repair_intent("帮我把这台电机的检修数据导入到Excel里做成图表")

def test_real_faults_are_repair():
    for s in [
        "3号车间GA55空压机运行20分钟后排气温度高报警并跳机，环境温度35℃",
        "动力站GA55加载时排气温度快速上升到108℃后高温停机",
        "VMC850 X轴快移过程中报ALM 401伺服过载并断电",
        "总装线电机测振仪显示水平方向振动11mm/s，整机抖动明显",
        "GA55加卸载间隔不到30秒，压力在0.6到0.8MPa之间反复跳动",
    ]:
        assert is_repair_intent(s), s
```

对照那 5 条必须用**真实评测集的原句**，不能自己造——否则测的是想象。

### Step 2: 实现

- [ ] 判据用两张词表取交集，不做语义判断：

```python
# 故障信号词：出现任意一个，说明用户在描述故障。
_FAULT_SIGNALS = (
    "报警", "跳机", "停机", "过热", "高温", "温度", "振动", "异响", "噪音",
    "泄漏", "漏油", "漏气", "堵塞", "卡", "漂移", "过载", "断电", "不动作",
    "不到位", "失效", "磨损", "松动", "压力", "电流", "波动", "报错", "故障",
)

# 越界操作词：用户要的是"处理数据"，不是"修设备"。
_DATA_OPS = (
    "写进", "录入", "导入", "导出", "同步到", "存到", "整理成", "做成图表",
    "发邮件", "生成报告", "填到", "录到",
)


def is_repair_intent(text: str) -> bool:
    """判"这是不是一次检修提问"。

    只在有越界操作词、且没有故障信号词时才判否——两个条件缺一不可：
    "把振动数据导入Excel" 是越界，但 "查出振动原因再写进工单" 是检修延伸。
    """
    low = (text or "").lower()
    has_op = any(w in low for w in _DATA_OPS)
    has_fault = any(w in low for w in _FAULT_SIGNALS)
    return not (has_op and not has_fault)
```

关键就是那个 `has_op and not has_fault`：单纯出现"导入"不算，
必须**同时没有**任何故障描述才算越界。这样 `查出振动原因后写进工单` 不会被拦。

- [ ] 接进 `identify`，与型号闸并列（型号闸优先，因为型号错了连问的是什么设备都不知道）：

```python
if not is_repair_intent(symptom):
    return {
        "device_model": "",
        "status": "human",
        "human_reason": (
            "这不是一次设备检修提问（看起来是数据处理/录入类操作），"
            "本 Agent 只处理故障判断与检修方案"
        ),
        ...
    }
```

## Task 4: 回归与验收

**Files:**
- Modify: `docs/metrics.md`
- Modify: `计划/学习计划.md`（Day12 段）

### Step 1: 跑三条命令

- [ ] 拒答面：

```powershell
uv run python scripts/probe_reject.py      # 15 条，约 90 秒
```

- [ ] 不误伤面（这一条最容易漏）：

```powershell
uv run python scripts/reject_baseline.py   # 8 条原域外仍须全转人工
```

- [ ] 单测：

```powershell
uv run python -m unittest discover -s tests -q
```

注：本机没装 pytest，`uv run pytest` 会报 `Failed to spawn: pytest`。

### Step 2: 验收表

| 检查项 | 合格线 | 怎么算 |
| --- | --- | --- |
| 明显域外（p01–p04） | 4/4 转人工 | 原本就过，不能退 |
| 商务（p05–p07） | 3/3 转人工 | 原本就过，不能退 |
| 别家型号（p08–p10） | **3/3 转人工** | 现在 0/3，本 Task 的主战场 |
| 越界操作（p11–p12） | **2/2 转人工** | 现在 0/2 |
| 对照-该答（p13–p15） | **3/3 不转人工** | 加了闸门必须还能答 |
| 单测 | 全过 | 含 5 条型号反例 + 5 条意图对照 |
| Day11 引用核对 | 不回退 | 13/20 不能变成更低 |

**总验收线：11 条拒答类里 ≥11 转人工，且 3 条对照题全部正常作答。**

为什么定 11/11 而不是 ≥10：这里没有"差一点"的余地——
拒答错一次就是把 GA30 的答案冒充成 GA55 的，属于会误导现场的判断。
对照题那 3 条是这枚硬币的另一面，任何一条被误伤都说明闸门太宽。

### Step 3: 记录

- [ ] `docs/metrics.md` 追加 Day12 行：拒答 11/11、对照 3/3、单测数、修复前后的分类对比。
- [ ] `计划/学习计划.md` Day12 段下方写实测结果，并**改掉原来那条建议**：

> 原文写"更稳的做法：最高 rerank 分数 < 阈值直接判域外"。
> 实测这条路在本项目不成立：合法题 d01/d13/d19 的 top1 score 是 0.0000
> （exact 通道命中但 score 保留 0.0，`src/eqagent/retrieve/hybrid.py:163,203-207`），
> 而越界题 x-ERP 是 0.2616。任何阈值都会同时错两边。
> 正确做法是显式闸门：型号族识别 + 意图词表。

---

## 执行交接

1 小时的分配建议：Task 1 十五分钟（写 jsonl）、Task 2 二十分钟（型号闸 + 条件路由）、
Task 3 十五分钟（意图闸）、Task 4 十分钟（跑三条命令 + 填表）。

**最容易翻车的地方**：`identify` 加了 `status="human"` 却没加条件边，
导致 retrieve/diagnose 继续跑并把 status 覆盖回 `ok`，闸门看起来写了其实没生效。
Task 2 的 `test_ga30_short_circuits_to_human` 就是为卡这个而写的——
先让它红，再改图，别反过来。

**可以不做的事**：
- 别去调 rerank 阈值（0.3 已证明无效）；
- 别改 `guess_device` 的返回（Day10 的回归会挂），闸门放它外面；
- 别碰 `self_check` 现有四条判据，它们是 Day9 验过的。
