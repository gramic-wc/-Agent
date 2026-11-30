# Day 7 计划 · 2 小时（2026-11-28 启动，2026-11-29 补跑完成，VLM 权限修复 + 图纸验收 + 周复盘）

> **今天的唯一硬目标**：先修通视觉模型权限，再给 **339 张图**生成可检索的 VLM 描述，
> 完成覆盖率、5 张人工抽查、图纸检索和 W1 回归。
>
> **只有“单图预检成功 + 覆盖率 ≥ 95% + 5 张抽查 + 图纸检索 + W1 不低于 Day5”全部有数字，
> 才能宣布 Day7 完成。**
>
> 如果 25 分钟内仍无法真实生成 1 条 VLM 描述，立即切到复盘分支，不再盲试模型或空跑全量。

## 0. 自然日与执行对齐（先看这里）

| 自然日 | 对应计划 | 实际完成 | 产物是否保留 |
| --- | --- | --- | --- |
| 2026-11-27 | Day6 | 旧模型 `qwen-vl-max-latest` 403；未生成可复用描述 | 否，只保留失败证据 |
| 2026-11-28 | Day7 第一次执行 | 找到 `qwen3-vl-plus`、修改 `.env`、单图预检成功；随后开始全量 VLM，日志到 **47 / 339** 后停止 | 否，进程未完成，`chunks.jsonl` 未写入 |
| 2026-11-29 | Day7 补跑与验收 | 从头全量 VLM **1 / 339 → 339 / 339**，重建 1956 块索引，完成抽查、图纸检索和 W1 回归 | 是，当前库使用这一代产物 |

**重复判定：**

- **有 47 次 API 调用重复**：11/28 已完成前 47 张，11/29 的全量任务因不支持断点续跑，又从第 1 张重新调用。
- **没有重复入库**：11/28 在 VLM 全部完成前不会写 `chunks.jsonl`；当前库是 11/29 一次性重建的 **1956 块 / 339 图**，没有重复点到 Qdrant。
- **今天新增的不是“再补 VLM”**：VLM 已全部完成；今天真正新增的是索引重建、5 张抽查、图纸检索和 W1 回归。
- **下一步不要再跑全量 VLM**：当前 `vlm_desc` 已是 **339 / 339**。只有明确要重建整库时才重新执行，否则会再次从第 1 张重复烧额度。

---

## 0.1 昨天到哪了

| 项目 | Day6 结果 | 对 Day7 的影响 |
| --- | --- | --- |
| Day5 门禁 | ✅ 通过 | 文本库干净，块数 **1956**，W1 基线可复用 |
| 总块数 / 图块数 | **1956 / 339** | VLM 不应改变块数 |
| 图片文件存在 | **339 / 339** | 不需要重新裁图 |
| `vlm_desc` 非空 | ❌ **0 / 339** | Day7 主目标仍未完成 |
| 旧主模型 | ❌ `qwen-vl-max-latest` 返回 `403 access_denied` | 模型名对当前账号不可用 |
| 错误备用模型 | ❌ `qwen-vl-plus` / `qwen-vl-max` 返回 `404 model_not_found` | 不能继续猜模型名 |
| **已确认可用模型** | ✅ `qwen3-vl-plus` | `/models` 接口中存在，单图真实调用成功 |
| 三自检 | ✅ `1956==1956`、孤儿点 0、不一致 0.0%、dense 30/30 | 失败没有污染文本库 |
| W1 | ✅ 术语 8/8、口语 8/8 | Day7 C 列不得下降 |
| 图纸检索 | ❌ **0 / 3** | 尚无任何 VLM 描述，不能判断检索链路 |

> **Day6 不是“跑得慢”，而是视觉模型权限阻塞。**
> 一次无权限长跑持续约 19 分钟、成功 0；修复后的代码会在第一张图 `403` 后快速退出。

**2026-11-29 补跑后的实测：**

| 项目 | 本轮结果 | 判定 |
| --- | --- | --- |
| VLM 日志 | 11/28 的 `day7_vlm.log` 停在 **47/339**；11/29 的 `day6_vlm.log` 共 **339** 条并到 `339/339` | ✅ 全量完成（日志名沿用历史文件名） |
| `vlm_desc` 非空 | **339 / 339** | ✅ 通过 |
| 设备分布 | GA55 **57** / VMC850 **256** / YE3 **26** | ✅ 三类均覆盖 |
| 描述写入检索文本 | **339 / 339** 的 `text` 均包含对应 `vlm_desc` | ✅ 通过 |
| 索引一致性 | 点数 **1956 == 1956**、孤儿点 **0**、不一致 **0.0%**、dense **30/30** | ✅ 通过 |
| 原图抽查 | **5 / 5** 未见明显幻觉 | ✅ 通过 |
| 图纸检索 | **3 / 3** 的 top5 出现相关 figure | ✅ 通过 |
| W1 回归 | 术语 **8/8**；口语 **5/8**；污染 **6/40 / 1/40** | ❌ 口语召回退化 |

---

## 今天的变量纪律

**主变量 = VLM 图纸描述。**

今天不改：

- `chunker.py`、正文切块、页眉规则；
- `top_k`、`RRF_K`、embedding、rerank；
- VLM prompt；
- 手册数据、`identify` 节点；
- 设备过滤策略。

**允许改的唯一代码层**：为了 VLM 调用正确性而修复错误处理、日志和预检。
如果只是账号/模型权限问题，只改 `.env`，不要继续改业务代码。

---

## 时间表（2 小时）

| 时段 | 主干路径 | 分钟 |
| --- | --- | --- |
| 0:00-0:10 | **门禁**：Git、Day6 指标、三自检、1956/339 基线 | 10 |
| 0:10-0:25 | **权限修复 + 单图预检** | 15 |
| 0:25-1:10 | **全量 VLM 描述 + 重嵌入/重建** | 45 |
| 1:10-1:20 | 休息 | 10 |
| 1:20-1:35 | **覆盖率 + 索引一致性** | 15 |
| 1:35-1:50 | **5 张人工抽查 + 图纸检索 + W1 回归** | 15 |
| 1:50-2:00 | **metrics + 提交 + 周复盘结论** | 10 |

**0:25 硬门禁**：

- 单图预检成功 → 走主干路径；
- 单图预检仍失败 → 立即停止，不跑全量，转“复盘分支”。

---

# 第一部分 · 门禁与基线（10 分钟）

```powershell
cd "D:\pi 工作文件夹\项目学习"

git status --short
git log -1 --oneline
Select-String -LiteralPath 'docs\metrics.md' -Pattern '2026-11-27' -Encoding UTF8
uv run python scripts/verify_day3.py 2>$null
```

基线：

```powershell
uv run python -c "import json,os,collections; rows=[json.loads(l) for l in open('data/index/chunks.jsonl',encoding='utf-8')]; figs=[r for r in rows if r.get('block_type')=='figure']; print('chunks=',len(rows)); print('figures=',len(figs)); print('vlm_ok=',sum(bool(r.get('vlm_desc')) for r in figs)); print('images_exist=',sum(bool(r.get('image_path') and os.path.exists(r['image_path'])) for r in figs)); print('by_device=',dict(collections.Counter(r.get('device_model') or '未识别' for r in figs)))"
```

合格基线：

- `chunks=1956`
- `figures=339`
- `vlm_ok=0`
- `images_exist=339`
- `GA55=57 / VMC850=256 / YE3=26`
- `verify_day3.py`：点数==行数、孤儿点 0、不一致 <1%、dense 30/30

---

# 第二部分 · 修通 VLM 权限（15 分钟）

## 2.1 配置已修复

如果找不到“可调用模型名”，不要继续在控制台模型广场里猜。直接让 API 返回当前 Key
实际可访问的模型：

```powershell
uv run python scripts/list_models.py
```

2026-11-29 当前 Key 实测返回的视觉模型：

- `qwen3-vl-plus`（本项目使用）
- `qwen-vl-ocr`
- `qwen-vl-ocr-2025-11-20`

因此 `.env` 中应写：

```dotenv
VLM_MODEL=qwen3-vl-plus
```

只做三件事：

1. 在阿里云百炼控制台确认账号已开通视觉理解模型；
2. 从控制台复制**当前账号可调用**的完整模型名；
3. 更新 `.env` 的 `VLM_MODEL=`，不把模型名写死在代码里。

已知错误：

- `qwen-vl-max-latest` → `403 access_denied`
- `qwen-vl-plus` → `404 model_not_found`
- `qwen-vl-max` → `404 model_not_found`

> `403` 是权限/访问被拒，`404` 是模型名不存在。
> 不要继续随手换模型名；必须从控制台确认当前可用模型。

**2026-11-28 定位，2026-11-29 全量验证：**

- 同一把 API key 调用 `qwen-plus` 和 `text-embedding-v3` 均成功，排除 key 失效；
- `/models` 返回的账号可用模型列表中有 `qwen3-vl-plus`；
- `.env` 已改为 `VLM_MODEL=qwen3-vl-plus`；
- 同一张图预检输出 `VLM_PREFLIGHT_OK`，返回非空中文描述。

## 2.2 单图真实预检

```powershell
uv run python -c "import json; from eqagent import llm; from eqagent.ingest.image_desc import PROMPT; rows=[json.loads(l) for l in open('data/index/chunks.jsonl',encoding='utf-8')]; r=next(x for x in rows if x.get('block_type')=='figure' and x.get('image_path')); print('image=',r['image_path']); desc=llm.vlm_describe(r['image_path'],PROMPT); print('VLM_PREFLIGHT_OK'); print(desc[:300])"
```

合格：

- 输出 `VLM_PREFLIGHT_OK`；
- 描述非空、中文可读；
- 没有 `401/403/404`。

不合格：

- 立即停止；
- 记录 request_id、HTTP 状态和错误文本；
- 不运行 `eq-ingest` 全量。

---

# 第三部分 · 全量 VLM + 重建（45 分钟，已于 2026-11-29 完成）

只有 2.2 成功才能执行。

> **当前不要重复执行本节。** 339 张图已经全部入库；再次运行会从第 1 张重新开始并覆盖当前索引。
> 本节保留为执行记录，只有明确决定“重建整库”时才使用。

```powershell
$env:PYTHONIOENCODING = 'utf-8'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new()
$OutputEncoding = [System.Text.UTF8Encoding]::new()
New-Item -ItemType Directory -Force 'data\index\logs' | Out-Null
$sw = [System.Diagnostics.Stopwatch]::StartNew()
$log = "data\index\logs\day7_vlm_full_$(Get-Date -Format 'yyyyMMdd_HHmmss').log"
uv run eq-ingest 2>&1 | Tee-Object -FilePath $log
$sw.Stop()
"耗时分钟: $([math]::Round($sw.Elapsed.TotalMinutes, 1))"
if ($LASTEXITCODE -eq 0) { "完整日志: $log" }
if ($LASTEXITCODE -ne 0) { throw "eq-ingest 失败，退出码 $LASTEXITCODE" }
```

## 3.1 运行观察点

- 日志必须出现成功的 `VLM n/339 ...`；
- 10 分钟内仍是 `0 / 339` 成功 → 停止；
- `401/403/404` → 权限/模型错误，立即停止；
- 连续 3 张失败 → 当前代码自动中止；
- `429` → 记录第几张，按实际进度判断是否当天继续；
- 不边跑边改 prompt。

## 3.2 失败保护

- `eq-ingest` 在 VLM 阶段失败时，不会写出新 `chunks.jsonl`；
- 失败后必须复核 `chunks.jsonl` / Qdrant 仍为 `1956 / 1956`；
- 不把失败日志当成“部分完成”；
- 不手删 `data/qdrant`。

---

# 第四部分 · 覆盖率 + 索引自检（15 分钟）

```powershell
uv run python -c "import json,collections,os; rows=[json.loads(l) for l in open('data/index/chunks.jsonl',encoding='utf-8')]; figs=[r for r in rows if r.get('block_type')=='figure']; ok=[r for r in figs if r.get('vlm_desc')]; print('chunks_after=',len(rows)); print('figures_after=',len(figs)); print('vlm_ok_after=',len(ok)); print('vlm_missing=',len(figs)-len(ok)); print('by_device_ok=',dict(collections.Counter(r.get('device_model') or '未识别' for r in ok))); print('images_exist=',sum(bool(r.get('image_path') and os.path.exists(r['image_path'])) for r in figs))"

uv run python scripts/verify_day3.py 2>$null
uv run python scripts/chunk_stats.py 2>$null
```

补跑前基线见 `计划/Day7任务资料/第四部分.txt`；本轮 2026-11-29 实测如下：

| 检查项 | 合格线 | 补跑前 → 实测 |
| --- | --- | --- |
| VLM 覆盖率 | ≥ **323 / 339** | ✅ **0 / 339 → 339 / 339**（100%） |
| 三类设备成功描述 | GA55 / VMC850 / YE3 均 > 0 | ✅ **0 / 0 / 0 → 57 / 256 / 26** |
| 描述写入 `text` | 覆盖图块中的所有描述 | ✅ **0 / 339 → 339 / 339** |
| 点数 == `chunks.jsonl` 行数 | 完全相等 | ✅ **1956 == 1956** |
| 孤儿点 | 0 | ✅ **0**（0.0%） |
| `payload.text` 不一致率 | < 1% | ✅ **0 / 1956 = 0.0%** |
| dense 条数 | 30/30 | ✅ **30/30** |
| 总块数 | 仍为 1956 | ✅ **1956 → 1956** |

**本部分结论：✅ VLM 覆盖与索引自检通过。** 339 张图全部生成描述，设备分布完整，描述均写入检索文本，Qdrant 与 `chunks.jsonl` 同代。Day7 是否最终通过仍取决于第五部分的图纸检索和 W1 回归。

如果覆盖率 90%~95%：

- 记录失败块 ID 与错误；
- 今天只能记“部分完成”；
- 明天只补失败项，不重跑全量。

如果覆盖率 < 90%：

- 今天不合格；
- 不写“已完成”；
- 先判断是权限、限流、图片格式还是 API 稳定性。

---

# 第五部分 · 人工抽查 + 图纸检索 + W1 回归（15 分钟）

## 5.1 选 5 张图

要求：GA55 2 张、VMC850 2 张、YE3 1 张。

```powershell
uv run python -c "import json; rows=[json.loads(l) for l in open('data/index/chunks.jsonl',encoding='utf-8')]; figs=[r for r in rows if r.get('block_type')=='figure' and r.get('vlm_desc')]; [print('\n',dev,*[(r['page'],r['chunk_id'],r['image_path'],r['vlm_desc'][:160]) for r in [x for x in figs if x['device_model']==dev][:n]],sep='\n  ') for dev,n in [('GA55',2),('VMC850',2),('YE3-160M',1)]]"
```

逐张打开 `image_path`，检查：

1. 图类型判断是否正确；
2. 部件名称、编号是否来自图面；
3. 是否编造了拆装顺序、尺寸、扭矩或接线关系；
4. 看不清时是否明确写“不清晰”。

**合格线：5/5 无明显幻觉。**

**2026-11-29 实测：5 / 5。** 抽查块：

- GA55 `p12:figure:1`、`p13:figure:2`；
- VMC850 `p10:figure:1`、`p10:figure:2`；
- YE3-160M `p1:figure:1`。

逐张对照原图后，部件编号、表格数值和外观结构均与描述一致；描述没有补造未见到的扭矩、拆装顺序或流向。

## 5.2 图纸检索

```powershell
uv run python -c "from eqagent.agent.tools import search_manual; qs=['GA55 油冷却器 结构 拆装','VMC850 刀库 结构 图','YE3 接线盒 接线图']; [print('\n###',q,*[(h['device_model'],h['doc_title'][:14],'p'+str(h['page']),h['block_type']) for h in search_manual(q,top_k=5)],sep='\n  ') for q in qs]"
```

记录：

- 3 条 query 中，top5 出现相关 `figure` 的条数；
- 命中的图是否确实对应问题；
- 如果没有 figure，对比描述是否进入 `text`，不要先调 `top_k` / RRF。

**合格线：至少 1 / 3 命中相关 figure。**

**2026-11-29 实测：3 / 3。**

- GA55 油冷却器/结构 query：top5 均为 figure，首条是整机安装与结构尺寸图；
- VMC850 刀库 query：top2 命中刀具/机构示意，首条是刀具库管理界面；
- YE3 接线盒 query：top1 命中接线盒防爆结构剖面图。

## 5.3 W1 回归

Day5/Day6 B 基线：

- 术语 **8 / 8**
- 口语 **8 / 8**
- 术语污染 **7 / 40**
- 口语污染 **2 / 40**

Day7 C：

- 术语 **8 / 8**
- 口语 **5 / 8**
- 术语污染 **6 / 40**
- 口语污染 **1 / 40**

**合格线：C 不低于 B。**

**结论：❌ 口语召回退化。** 按 Day5 的页码目标口径，d03（`GA55_user_manual p31`）、d04（`GA55_维护保养规范_团标 p13`）、d07（`GA55_user_manual p20`）掉出 top5；其余 5 条仍在 top5。污染率下降不能抵消召回率下降。

> 若下降 1 条，先看是否是图块描述挤掉正文/表格；当天不改检索参数。

---

# 第六部分 · 收尾与周复盘（10 分钟）

## 6.1 写 `docs/metrics.md`

模板：

```markdown
| 2026-11-29（Day7 实测） | 修通 VLM 权限并完成图纸描述/重建（当前 prompt 不变） | — | — | — | — | — | VLM **0/339 → 339/339**；设备分布 GA55 57 / VMC850 256 / YE3 26；抽查 **5/5**；图纸检索 **3/3**；索引 **1956==1956**、孤儿点 0、不一致 0.0%、dense 30/30；W1 B 术语 8/8、口语 8/8 → C 术语 **8/8**、口语 **5/8**；术语污染 7/40→**6/40**、口语污染 2/40→**1/40**；日志成功 339、失败 0 |
```

## 6.2 周复盘：写 3 个坑

从本周已经出现的事实中选，不写空话：

1. **G 类：索引与切块不同代**——孤儿点和错位文本会让 dense 假性不足；
2. **页眉规则过宽**——重复短句不等于页眉，需要页面位置和原始字号中位数保护；
3. **VLM 403 被吞掉并重试**——配置预检必须真实调用，鉴权错误必须 fail-fast。

每条都补一句“下次怎么防”。

## 6.3 提交

```powershell
git status --short
git diff --stat
git add -A
git commit -m "test(vlm): 完成Day7图纸描述与检索验收；记录口语召回回归"
git push
```

如果 VLM 仍未通：

```text
wip(vlm): Day7 VLM权限仍未通；保留单图预检与失败证据
```

## 6.4 给 Day8 留一句话

> Day7 的 VLM 覆盖率是 **339 / 339**，抽查 **5 / 5**，图纸检索 **3 / 3**，W1 **B → C = 口语 8/8 → 5/8**。
> Day8 的第一件事应该是：**定位图块描述挤占正文/表格 top5 的位置，修复口语召回回归，再进入完整作业卡。**
> VLM 覆盖与图纸检索已过线；当前阻塞是 W1 口语召回下降，不是模型权限或图片缺失。

---

# 分支 B · 0:25 权限仍不通（必须执行）

如果单图预检仍返回 `401/403/404` 或网络拒绝：

1. **立刻停止 VLM 全量**；
2. 记录模型名、HTTP 状态、request_id、错误文本；
3. 不再尝试猜测模型名；
4. 用剩余时间完成：
   - Week 1 周复盘；
   - 3 个坑及防复发措施；
   - 检查 `.env`、百炼账号权限和可用模型清单；
   - 更新 `docs/metrics.md` 的 Day7 阻塞行；
   - 提交失败证据和下一步操作清单。

**分支 B 的结论只能是“外部权限阻塞”，不能写成“VLM 已部分完成”。**

---

# 附 · 今天不做的

| 内容 | 为什么不做 |
| --- | --- |
| 补 GA55/VMC850 手册 | 会和 VLM 覆盖率形成两个变量 |
| 改 VLM prompt | 先证明当前 prompt 能跑通，再谈质量优化 |
| 改 `chunker.py` / `top_k` / `RRF_K` | Day5 基线刚稳定，不能混变量 |
| 改 embedding / rerank 模型 | 成本高且会污染 W1 回归 |
| `identify` 型号识别 | Day8 之后再处理 |
| 随机试更多模型名 | `404 model_not_found` 已证明这是无效排查 |

---

# 附 · Day7 硬验收

| 验收项 | 合格线 |
| --- | --- |
| 单图预检 | 1 张真实图片返回非空中文描述 |
| VLM 覆盖率 | ≥ 323 / 339 |
| 三类设备 | GA55 / VMC850 / YE3 均 > 0 |
| 人工抽查 | 5 / 5 无明显幻觉 |
| 图纸检索 | 至少 1 / 3 query 的 top5 出现相关 figure |
| 索引一致 | 点数 == 行数、孤儿点 0、不一致 <1%、dense 30/30 |
| W1 回归 | C 不低于 B |
| 块数 | 仍为 1956 |

