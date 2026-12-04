"""检修作业 Agent：LangGraph 状态机。

流程：identify → retrieve → diagnose → plan → self_check →(ok/human)→ finalize
                                              └─(retry)→ diagnose（最多 1 次）

要点：模型只能引用 [E1]..[En] 这类证据编号，引用映射由代码完成，
     所以作业卡里不可能出现"模型编出来的文档出处"。
"""

from __future__ import annotations

import logging
import re
from functools import lru_cache
from typing import Literal, TypedDict

import jieba
from langgraph.graph import END, StateGraph

from .. import llm
from ..config import DEVICES, device_type_of, guess_device
from ..schema import Cause, Citation, SparePart, Step, WorkCard
from . import tools

log = logging.getLogger(__name__)

MAX_TRIES = 1
MIN_CONFIDENCE = 0.35

SYSTEM = (
    "你是资深设备维修工程师，负责把现场故障描述转成可执行的检修作业卡。"
    "我给你若干条证据（编号 E1、E2…），你只能依据这些证据判断，"
    "每条结论必须标注它引用的证据编号。证据不足时明确说证据不足，不要编造。"
    "每条原因至少要引用一条标记为“手册”的证据（source_type=manual）；"
    "历史工单只能补充，不能单独支撑原因；"
    "找不到手册依据时，不要用历史工单凑数；"
    "不允许引用不存在的 En。"
)

DIAG_SCHEMA = """输出 JSON：
{{"causes":[{{"cause":"原因（≤20字）","confidence":0.0,"refs":["E1"]}}],
 "alarm_code":"",
 "need_more_info":"缺少什么信息才能判断，没有就留空"}}
最多 3 条原因，confidence 取 0~1。
每条原因的 refs 至少包含一条标记为“手册”的证据；历史工单只能作为补充。"""

PLAN_SCHEMA = """输出 JSON：
{{"steps":[{{"no":1,"action":"具体动作","risk":"low|medium|high","safety":"安全要点"}}],
 "tools":["工具"],
 "spare_parts":[{{"code":"","name":"","qty":1}}],
 "est_man_hours":1.5}}
步骤 3~8 条，按现场执行顺序。高风险动作（带电/带压/高处/旋转部件）risk 必须为 high。"""


class AgentState(TypedDict, total=False):
    symptom: str
    alarm_code: str
    device_model: str
    evidence: list[dict]
    causes: list[dict]
    plan: dict
    workcard: dict
    status: Literal["ok", "retry", "human"]
    human_reason: str
    evidence_completeness: float
    manual_citation_coverage: float
    tries: int
    trace: list[str]


# ---------------------------------------------------------------- 证据摘录
# 表格块原文常以空表头网格开头（`| 单位名称： |  |  |  |`），直接按字符位置取前
# N 字会把真正有内容的行整段切掉，模型看到的和引用里留下的都只剩空单元格。
# 这里改成按"与当前问题相关的行"取窗口。
QUOTE_BUDGET = 400
MODEL_VIEW_BUDGET = 600
# 低信息引用：封面标题、安全规程这类页，页码和原文都对，但撑不起任何一条原因。
# 单看长度会误伤 G60/G601 那种 54 字却高度对口的引用，单看词汇会误伤
# 「中文原因引英文手册」这种天然零重叠的正常引用，所以两个条件同时成立才算。
LOW_INFO_CHARS = 80
LOW_INFO_TERMS = 2
_WS = re.compile(r"\s+")
_TABLE_RULE = re.compile(r"^[\|\-:\s]+$")


def _meaningful(line: str) -> bool:
    """去掉分隔符后还有没有内容——空表头行和 `| --- |` 都算没内容。"""
    return bool(_WS.sub("", line).replace("|", ""))


# GA55 的说明书是英文，故障描述是中文，按字面永远匹配不上（这正是 C01/C03/C04
# 截到无关表格的原因）。这张小词表只服务于"从长块里挑哪几行"，把中文原因里的
# 关键词映射到手册里的英文写法；它不参与检索、不参与打分，也不改变证据本身。
GLOSSARY = {
    "油冷却器": ("oil cooler", "cooler"),
    "冷却器": ("cooler",),
    "散热": ("cooling", "cooler"),
    "冷却水": ("cooling water",),
    "温度": ("temperature",),
    "排气温度": ("outlet temperature", "element outlet temperature"),
    "环境温度": ("ambient temperature",),
    "油过滤器": ("oil filter",),
    "空气过滤器": ("air filter",),
    "过滤器": ("filter",),
    "油分离器": ("oil separator",),
    "油气分离": ("oil separator",),
    "分离": ("separator",),
    "压差": ("pressure difference",),
    "压力": ("pressure",),
    "油压": ("oil pressure",),
    "排气压力": ("outlet pressure", "delivery air pressure"),
    "卸载": ("unloading",),
    "加载": ("loading",),
    "油位": ("oil level",),
    "油品": ("oil",),
    "变质": ("deteriorat",),
    "寿命": ("lifetime",),
    "运行小时": ("running hours",),
    "保养": ("maintenance",),
    "更换": ("replace",),
    "泄漏": ("leak",),
    "振动": ("vibration",),
    "电流": ("current",),
    "过载": ("overload",),
    "轴承": ("bearing",),
    "主轴": ("spindle",),
    "电机": ("motor",),
    "联轴器": ("coupling",),
    "齿轮": ("gear",),
    "回零": ("homing", "reference point"),
    "参考点": ("reference point",),
    "撞块": ("dog", "deceleration"),
    "减速": ("deceleration",),
    "刀库": ("magazine",),
    "刀套": ("pot", "tool pot"),
    "机械手": ("arm",),
    "换刀": ("tool change",),
    "定向": ("orientation",),
    "原点": ("origin",),
    "限位": ("limit",),
    "伺服": ("servo",),
    "编码器": ("encoder",),
    "报警": ("alarm",),
    "绝缘": ("insulation",),
    "绕组": ("winding",),
}


def _focus_terms(focus: str) -> set[str]:
    """把焦点文本切成检索词，并把中文关键词补上手册里的英文写法。"""
    terms = {t for t in jieba.lcut(focus or "") if len(t) > 1}
    for zh, ens in GLOSSARY.items():
        if zh in (focus or ""):
            terms.update(ens)
    return terms


def _is_low_info(citation: dict, cause: str) -> bool:
    """引文既短又与本原因没有共同词 → 大概率是检索命中了封面/目录/安全规程。"""
    quote = citation.get("quote") or ""
    if len(_WS.sub("", quote)) >= LOW_INFO_CHARS:
        return False
    return len(_focus_terms(cause) & _focus_terms(quote)) < LOW_INFO_TERMS


def _diagnose_focus(state: AgentState) -> str:
    """证据窗口要以"现场症状"为中心，不能以报警码为中心（报警码往往不在手册正文里）。"""
    return f"{state.get('symptom', '')} {state.get('device_model', '')}".strip()


def _excerpt(text: str, focus: str = "", budget: int = QUOTE_BUDGET) -> str:
    """取整块里最能说明问题的一段：以最相关的行为中心，向两侧扩展到预算上限。"""
    body = (text or "").strip()
    if len(body) <= budget:
        return body

    rows = [
        ln.strip()
        for ln in body.splitlines()
        if _meaningful(ln) and not _TABLE_RULE.match(ln.strip())
    ]
    if not rows:
        return body[:budget]

    # 型号名（GA55/VMC850）这类词几乎每行都有，按出现行数把它们筛掉，
    # 否则打分最高的是"到处都有 GA55"的无关行。筛掉之后一个可用词都不剩时，
    # 退回不按频率加权的打分，保证不会比原来更差。
    terms = _focus_terms(focus)
    limit = max(2, int(len(rows) * 0.3))
    df = {t: sum(1 for ln in rows if t in ln) for t in terms}
    weights = {t: 1.0 / df[t] for t in terms if 0 < df[t] <= limit}
    if weights:
        scores = [sum(w for t, w in weights.items() if t in ln) for ln in rows]
    else:
        scores = [sum(1 for t in terms if t in ln) for ln in rows]
    best = max(range(len(rows)), key=lambda i: (scores[i], -i))
    if scores[best] <= 0:
        return body[:budget]
    if len(rows[best]) > budget:
        return rows[best][:budget]

    lo = hi = best
    used = len(rows[best])
    while True:
        grew = False
        if hi + 1 < len(rows) and used + len(rows[hi + 1]) + 1 <= budget:
            used += len(rows[hi + 1]) + 1
            hi += 1
            grew = True
        if lo - 1 >= 0 and used + len(rows[lo - 1]) + 1 <= budget:
            used += len(rows[lo - 1]) + 1
            lo -= 1
            grew = True
        if not grew:
            break

    head = "…" if lo > 0 else ""
    tail = "…" if hi < len(rows) - 1 else ""
    return head + "\n".join(rows[lo : hi + 1]) + tail


# ---------------------------------------------------------------- 工具函数
def _render_evidence(evidence: list[dict], focus: str = "") -> str:
    if not evidence:
        return "（无检索结果）"
    lines = []
    for ev in evidence:
        if ev.get("source_type") == "case":
            case_id = str(ev.get("doc_id", "")).removeprefix("case:")
            label = f"历史工单 {case_id}".strip()
        else:
            title = ev.get("doc_title") or ev.get("doc_id") or "未知手册"
            page = int(ev.get("page") or 0)
            label = f"手册《{title}》" + (f"第{page}页" if page > 0 else "页码未知")
            if ev.get("block_type") == "figure" and ev.get("figure_no"):
                label += f" 图{ev['figure_no']}"
            elif ev.get("block_type") == "table":
                label += " 表格"
        body = (ev.get("text") or "").strip().replace("\n", " ")
        lines.append(
            f"[{ev['id']}] {label}：{_excerpt(body, focus, MODEL_VIEW_BUDGET)}"
        )
    return "\n".join(lines)


def _ev_index(evidence: list[dict]) -> dict[str, dict]:
    return {ev["id"]: ev for ev in evidence}


def _to_citation(ev: dict, focus: str = "") -> Citation:
    return Citation(
        source_type=ev.get("source_type", "manual"),
        chunk_id=ev.get("chunk_id", ""),
        doc_id=ev.get("doc_id", ""),
        doc_title=ev.get("doc_title", ""),
        page=int(ev.get("page") or 0),
        block_type=ev.get("block_type", ""),
        figure_no=ev.get("figure_no", ""),
        quote=_excerpt(ev.get("text") or "", focus, QUOTE_BUDGET),
    )


def _latency_note(trace: list[str], msg: str) -> list[str]:
    return [*trace, msg]


# ---------------------------------------------------------------- 节点
def identify(state: AgentState) -> AgentState:
    symptom = state.get("symptom", "")
    model = state.get("device_model") or guess_device(symptom)
    note = f"identify: 型号={model or '未识别'}"
    return {
        "device_model": model,
        "tries": state.get("tries", 0),
        "trace": _latency_note(state.get("trace", []), note),
    }


def retrieve(state: AgentState) -> AgentState:
    symptom = state.get("symptom", "")
    model = state.get("device_model") or None
    query = f"{symptom} {state.get('alarm_code','')}".strip()

    manual = tools.search_manual(query, device_model=model, top_k=6)
    cases = tools.search_cases(symptom, device_model=model, top_k=4)

    evidence: list[dict] = []
    for i, hit in enumerate(manual, 1):
        evidence.append({"id": f"E{i}", "source_type": "manual", **hit})
    for j, case in enumerate(cases, len(evidence) + 1):
        evidence.append(
            {
                "id": f"E{j}",
                "source_type": "case",
                "chunk_id": case.get("case_id", ""),
                "doc_id": f"case:{case.get('case_id','')}",
                "doc_title": f"历史工单 {case.get('case_id','')}",
                "page": 0,
                "block_type": "sop",
                "figure_no": "",
                "section": "历史工单",
                "text": (
                    f"症状：{case.get('symptom','')}；判定原因：{case.get('cause','')}；"
                    f"处理：{case.get('solution','')}；耗时：{case.get('man_hours','')}h"
                ),
                "score": 0.0,
            }
        )
    note = f"retrieve: 手册 {len(manual)} 条 / 工单 {len(cases)} 条"
    return {"evidence": evidence, "trace": _latency_note(state.get("trace", []), note)}


def diagnose(state: AgentState) -> AgentState:
    evidence = state.get("evidence") or []
    if not evidence:
        return {
            "causes": [],
            "status": "human",
            "human_reason": "知识库无相关内容（可能还未入库或型号不匹配）",
            "trace": _latency_note(state.get("trace", []), "diagnose: 无证据，转人工"),
        }
    user = (
        f"设备型号：{state.get('device_model') or '未知'}\n"
        f"故障描述：{state.get('symptom','')}\n"
        f"报警码：{state.get('alarm_code') or '无'}\n\n"
        f"证据：\n{_render_evidence(evidence, _diagnose_focus(state))}\n\n{DIAG_SCHEMA}"
    )
    try:
        data = llm.json_chat(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
        )
    except (llm.LLMError, ValueError) as exc:
        log.warning("diagnose 解析失败：%s", exc)
        return {
            "causes": [],
            "status": "human",
            "human_reason": f"模型输出异常：{exc}",
            "trace": _latency_note(state.get("trace", []), "diagnose: 解析失败"),
        }

    index = _ev_index(evidence)
    causes = []
    for item in (data.get("causes") or [])[:3]:
        cause = str(item.get("cause", "")).strip()
        focus = f"{cause} {state.get('symptom', '')}"
        refs = [index[r] for r in (item.get("refs") or []) if r in index]
        citations = [
            _to_citation(ev, focus).model_dump() for ev in refs
        ]
        # 封面标题、安全规程这类引用，页码对、原文对，但撑不起任何结论。
        # 留着它会让 out "看起来有手册依据"，所以在卡片里就当它不存在；
        # 如果这条原因因此没有引用了，self_check 会判重判/转人工，这是对的。
        kept = [
            cit
            for cit in citations
            if cit.get("source_type") != "manual"
            or int(cit.get("page") or 0) <= 0
            or not _is_low_info(cit, cause)
        ]
        dropped = len(citations) - len(kept)
        if dropped:
            log.info("diagnose: 丢弃 %d 条低信息引用（%s）", dropped, cause)
        causes.append(
            {
                "cause": cause,
                "confidence": float(item.get("confidence") or 0.0),
                "citations": kept,
            }
        )
    note = f"diagnose: {len(causes)} 条原因"
    return {
        "causes": causes,
        "alarm_code": state.get("alarm_code") or data.get("alarm_code", ""),
        "trace": _latency_note(state.get("trace", []), note),
    }


def plan(state: AgentState) -> AgentState:
    evidence = state.get("evidence") or []
    causes = state.get("causes") or []
    cause_lines = "\n".join(
        f"- {c['cause']}（置信度 {c['confidence']:.2f}，引用 {len(c['citations'])} 条）"
        for c in causes
    )
    user = (
        f"设备型号：{state.get('device_model') or '未知'}\n"
        f"故障描述：{state.get('symptom','')}\n"
        f"已判定原因：\n{cause_lines or '（无）'}\n\n"
        f"证据：\n{_render_evidence(evidence, _diagnose_focus(state))}\n\n{PLAN_SCHEMA}"
    )
    try:
        data = llm.json_chat(
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}]
        )
    except (llm.LLMError, ValueError) as exc:
        log.warning("plan 解析失败：%s", exc)
        data = {}
    return {"plan": data, "trace": _latency_note(state.get("trace", []), "plan: 作业卡草稿")}


def self_check(state: AgentState) -> AgentState:
    causes = state.get("causes") or []
    evidence = state.get("evidence") or []
    trace = state.get("trace", [])

    if not causes or not evidence:
        return {
            "status": "human",
            "human_reason": state.get("human_reason") or "无可靠原因",
            "trace": _latency_note(trace, "self_check: 无原因 → 转人工"),
        }

    cited = [c for c in causes if c.get("citations")]
    completeness = len(cited) / len(causes)
    manual_cited = [
        c
        for c in causes
        if any(
            cit.get("source_type") == "manual"
            and int(cit.get("page") or 0) > 0
            and not _is_low_info(cit, c.get("cause", ""))
            for cit in c.get("citations", [])
        )
    ]
    low_info = [
        c
        for c in causes
        if c.get("citations")
        and not any(
            cit.get("source_type") == "manual"
            and int(cit.get("page") or 0) > 0
            and not _is_low_info(cit, c.get("cause", ""))
            for cit in c.get("citations", [])
        )
    ]
    manual_coverage = len(manual_cited) / len(causes)
    top_conf = max(float(c.get("confidence") or 0.0) for c in causes)

    if (
        completeness < 1.0 or manual_coverage < 1.0
    ) and state.get("tries", 0) < MAX_TRIES:
        return {
            "status": "retry",
            "tries": state.get("tries", 0) + 1,
            "evidence_completeness": completeness,
            "manual_citation_coverage": manual_coverage,
            "trace": _latency_note(
                trace,
                f"self_check: 引用完整率 {completeness:.0%}, "
                f"手册引用覆盖率 {manual_coverage:.0%} → 重判",
            ),
        }

    reason = ""
    if not state.get("device_model"):
        reason = "设备型号未识别，需人工确认"
    elif top_conf < MIN_CONFIDENCE:
        reason = f"最高置信度 {top_conf:.2f} 低于阈值 {MIN_CONFIDENCE}"
    elif completeness < 1.0:
        reason = "部分结论缺少可追溯引用"
    elif manual_coverage < 1.0:
        reason = "部分结论缺少手册页码引用"

    note = (
        f"self_check: 引用完整率 {completeness:.0%}, "
        f"手册引用覆盖率 {manual_coverage:.0%}, 最高置信度 {top_conf:.2f}"
    )
    if low_info:
        note += f", 低信息引用被拒 {len(low_info)} 条"
    return {
        "status": "human" if reason else "ok",
        "human_reason": reason,
        "evidence_completeness": completeness,
        "manual_citation_coverage": manual_coverage,
        "trace": _latency_note(trace, note),
    }


def finalize(state: AgentState) -> AgentState:
    plan_data = state.get("plan") or {}
    steps = [
        Step(
            no=int(s.get("no") or i + 1),
            action=str(s.get("action", "")).strip(),
            risk=s.get("risk") if s.get("risk") in {"low", "medium", "high"} else "medium",
            safety=str(s.get("safety", "")),
        )
        for i, s in enumerate(plan_data.get("steps") or [])
        if str(s.get("action", "")).strip()
    ]
    parts = [
        SparePart(
            code=str(p.get("code", "")),
            name=str(p.get("name", "")),
            qty=int(p.get("qty") or 1),
        )
        for p in (plan_data.get("spare_parts") or [])
        if str(p.get("name", "")).strip()
    ]
    status = state.get("status") or "human"

    card = WorkCard(
        device_model=state.get("device_model", ""),
        device_type=device_type_of(state.get("device_model", "")),
        fault_summary=state.get("symptom", ""),
        alarm_code=state.get("alarm_code", ""),
        causes=[Cause(**c) for c in (state.get("causes") or [])],
        steps=steps,
        tools=[str(t) for t in (plan_data.get("tools") or []) if str(t).strip()],
        spare_parts=parts,
        est_man_hours=float(plan_data.get("est_man_hours") or 0.0),
        need_human=status == "human",
        human_reason=state.get("human_reason", "") if status == "human" else "",
        evidence_completeness=float(state.get("evidence_completeness") or 0.0),
        manual_citation_coverage=float(
            state.get("manual_citation_coverage") or 0.0
        ),
        trace=state.get("trace", []),
    )
    if card.need_human:
        card.trace = _latency_note(card.trace, f"escalate: {card.human_reason}")
        tools.escalate_to_human(card.human_reason, card.fault_summary)
    return {"workcard": card.model_dump()}


def route(state: AgentState) -> str:
    return {"ok": "finalize", "human": "finalize", "retry": "diagnose"}.get(
        state.get("status") or "human", "finalize"
    )


# ---------------------------------------------------------------- 组图
@lru_cache(maxsize=1)
def build_graph():
    g = StateGraph(AgentState)
    g.add_node("identify", identify)
    g.add_node("retrieve", retrieve)
    g.add_node("diagnose", diagnose)
    g.add_node("plan", plan)
    g.add_node("self_check", self_check)
    g.add_node("finalize", finalize)

    g.set_entry_point("identify")
    g.add_edge("identify", "retrieve")
    g.add_edge("retrieve", "diagnose")
    g.add_edge("diagnose", "plan")
    g.add_edge("plan", "self_check")
    g.add_conditional_edges(
        "self_check", route, {"finalize": "finalize", "diagnose": "diagnose"}
    )
    g.add_edge("finalize", END)
    return g.compile()


def run_agent(
    symptom: str, device_model: str = "", alarm_code: str = ""
) -> WorkCard:
    model = device_model or guess_device(symptom)
    state: AgentState = {
        "symptom": symptom,
        "alarm_code": alarm_code,
        "device_model": model if model in DEVICES else "",
        "tries": 0,
        "trace": [],
    }
    if model and model not in DEVICES:
        state["trace"] = [f"identify: 型号 {model} 不在支持列表 {list(DEVICES)}"]
    out = build_graph().invoke(state)
    return WorkCard(**out["workcard"])
