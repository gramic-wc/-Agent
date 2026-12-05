"""单条引用的透视镜：一条 Cxx 为什么没通过，一次问清楚。

为什么需要它：
    核对表里写"FAIL-SUPPORT / 窗口未覆盖"，是人眼翻 PDF 得出来的结论。
    下次再来一条新失败，还得从头翻一遍。这个脚本把那套动作固化成三级检查，
    并把它归到 Day11 核对表 Task 3 的分类（A 类 / C 类 / 页码错 / 图错）。

    它是**线索机**，不是判官：它只回答"缺什么、缺在哪"，通过与否仍由人按
    核对表口径判定（因为有些失败是因果推断问题，机器判不了，见 C01）。

三级检查：
    ① 页码对不对        —— 打开 PDF 该页，引文切 8 字滑窗看命中率
    ② 引文是怎么来的    —— 用当前代码重算，一致=窗口；不一致=清单过期
    ③ 关键证据在哪      —— 原因里的词在整块里有没有、在引文里有没有、
                          命中行有几行没进引文

用法：
    uv run python scripts/cite_check.py C06
    uv run python scripts/cite_check.py C13 --full
    uv run python scripts/cite_check.py C06 --quote "某段我自己贴的引文"
    uv run python scripts/cite_check.py --chunk "VMC850_GSK983M_PLC使用说明:p20:text:63" \
        --cause "回零方向设定与减速撞块不匹配"

不联网、不调 LLM、不改索引：只读 chunks.jsonl、逐场景缓存、评测集和本地 PDF。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eqagent.agent.graph import (  # noqa: E402
    GLOSSARY,
    QUOTE_BUDGET,
    _excerpt,
    _focus_terms,
)

CHUNKS_PATH = ROOT / "data" / "index" / "chunks.jsonl"
EVAL_PATH = ROOT / "data" / "eval" / "dev.jsonl"
AUDIT_MD = ROOT / "计划" / "Day11任务资料" / "1. 引用核对清单.md"
CACHE_DIR = ROOT / "data" / "cache" / "day11_citations"
MANUALS_DIR = ROOT / "data" / "manuals"

# PDF 抽取的排版噪声：点引线、竖线、省略号、各种空白。比对前两边都要过一遍。
_JUNK = re.compile(r"[\s|.·…\-—]+")
_WIN = 8  # 滑窗宽度：太短会假命中，太长会被一个错字打断
_CJK = re.compile(r"[\u4e00-\u9fff]")

# 关系词/虚词：它们不在原文里不算证据缺失（否则 C15 的"匹配"会误报成判因错）。
_STOP = {
    "匹配", "导致", "不良", "造成", "引起", "出现", "发生", "相关",
    "影响", "情况", "问题", "异常", "故障", "可能", "由于", "因为",
}

# 状态判语：手册写"部件 + 参数/限值"，不会写"干涸/失效/不当"这种结论词。
# 这类词缺席是正常的，不能据此说"这块讲的是别的事"；只有**部件名词**缺席才是 C 类。
_STATE = {
    "失效", "干涸", "不当", "增大", "减小", "松动", "堵塞", "阻塞",
    "丢失", "漂移", "磨损", "老化", "变形", "断裂", "过热", "偏低", "偏高",
    "设置", "模式", "设定", "调整", "检查", "处理", "原因", "排除",
    "切换", "异常", "不匹配",
}

# 只给定位工具用的词表补丁：这些是"同一部件的手册写法"，补进来才不会误报成缺证据。
# 不影响生产代码（`graph.py` 的 GLOSSARY 只管挑行，不参与这里的判定）。
_EXTRA_ALIAS = {
    "档位": ("一档", "二档", "档", "range"),
    "油过滤器": ("oilfilter", "oil filter", "滤芯"),
    "油气分离": ("separator", "油分离"),
    "地脚": ("底脚", "安装", "foundation"),
    "螺栓": ("螺钉", "紧固件", "bolt", "screw"),
}


def norm(text: str) -> str:
    # 必须统一小写：手册是英文，`Oilfilterlifetime` 里含 `oil filter`，
    # 不折行大小写就会把"整块里明明有"误报成"整块里没有"（C04 就是这么误报的）。
    return _JUNK.sub("", (text or "").lower())


def unescape_cell(cell: str) -> str:
    return cell.replace("\\|", "|").strip()


def load_symptoms() -> dict[str, str]:
    """场景 ID → 现场症状。重算窗口必须用它，因为 focus 是"原因 + 症状"。"""
    out: dict[str, str] = {}
    if EVAL_PATH.exists():
        for line in EVAL_PATH.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            item = json.loads(line)
            out[item["id"]] = item.get("symptom", "")
    return out


def load_audit_rows() -> dict[str, dict]:
    """把 1. 引用核对清单.md 解析成 {C01: {...}}。"""
    rows: dict[str, dict] = {}
    if not AUDIT_MD.exists():
        return rows
    for line in AUDIT_MD.read_text(encoding="utf-8").splitlines():
        if not line.startswith("| C"):
            continue
        cells = [c.strip() for c in line.split(" | ")]
        if len(cells) < 9:
            continue
        cid = cells[0].lstrip("| ").strip()
        rows[cid] = {
            "id": cid,
            "scenario": cells[1],
            "cause": cells[2],
            "doc_id": cells[3],
            "page": int(cells[4]),
            "block_type": cells[5],
            "figure_no": cells[6],
            "chunk_id": cells[7],
            "quote": unescape_cell(" | ".join(cells[8:])),
        }
    return rows


def find_quote_by_chunk(chunk_id: str) -> dict | None:
    """清单里没有时，从逐场景缓存里反查这条 chunk 当初挂在哪个原因上。"""
    for path in sorted(CACHE_DIR.glob("*.json")):
        try:
            rows = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        for row in rows:
            cit = row.get("citation") or {}
            if cit.get("chunk_id") == chunk_id:
                return {
                    "id": "-",
                    "scenario": path.stem,
                    "cause": row.get("cause", ""),
                    "doc_id": cit.get("doc_id", ""),
                    "page": int(cit.get("page") or 0),
                    "block_type": cit.get("block_type", ""),
                    "figure_no": cit.get("figure_no", ""),
                    "chunk_id": chunk_id,
                    "quote": cit.get("quote", ""),
                }
    return None


def load_chunks() -> dict[str, dict]:
    out: dict[str, dict] = {}
    if not CHUNKS_PATH.exists():
        return out
    with CHUNKS_PATH.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                row = json.loads(line)
                out[row["chunk_id"]] = row
    return out


def pdf_page_text(doc_id: str, page: int) -> str | None:
    try:
        import pymupdf
    except ImportError:
        return None
    pdf = next(MANUALS_DIR.rglob(f"{doc_id}.pdf"), None)
    if pdf is None:
        return None
    try:
        with pymupdf.open(pdf) as doc:
            if page < 1 or page > doc.page_count:
                return ""
            return doc[page - 1].get_text()
    except Exception:  # noqa: BLE001 —— 体检脚本不该因为坏 PDF 崩掉
        return None


def window_hit_rate(page_text: str, quote: str) -> tuple[int, int]:
    """引文切成 8 字窗口，看多少个能在页面正文里找到。"""
    qn, pn = norm(quote), norm(page_text)
    windows = [qn[i : i + _WIN] for i in range(0, max(0, len(qn) - _WIN + 1), _WIN)]
    if not windows:
        return 0, 0
    return sum(1 for w in windows if w in pn), len(windows)


def concepts(cause: str) -> dict[str, list[str]]:
    """把原因拆成"概念 → 该概念的等价写法"。

    中文原因配英文手册时，一个概念会有多种写法（油冷却器 = oil cooler / cooler）。
    整块里出现任意一种就算这个概念在；引文里出现任意一种就算被覆盖。
    按概念而不是按词统计，才不会把"英文词没出现"误报成证据缺失。
    """
    groups: dict[str, list[str]] = {}
    for term in _focus_terms(cause):
        if term in _STOP or len(norm(term)) < 2:
            continue
        keys = [
            zh for zh, ens in GLOSSARY.items() if term == zh or term in ens
        ]
        if keys:
            for zh in keys:
                variants = [zh, *GLOSSARY[zh], *_EXTRA_ALIAS.get(zh, ())]
                groups.setdefault(zh, [])
                groups[zh].extend(v for v in variants if v not in groups[zh])
        else:
            extra = list(_EXTRA_ALIAS.get(term, ()))
            groups.setdefault(term, [term, *extra])
    return groups


def present(group: list[str], target_norm: str) -> bool:
    return any(norm(v) in target_norm for v in group)


def check_terms(
    block: str, quote: str, cause: str
) -> tuple[list[str], list[str], list[str], list[str]]:
    """返回 (整块没有的部件词, 整块有但引文没覆盖的, 命中的行, 缺席的状态词)。

    部件词和状态词要分开：手册不会写"失效/干涸/不当"这种结论，
    它们缺席是常态；只有**部件词**缺席才证明"这块讲的是别的事"。
    """
    groups = concepts(cause)
    bn, qn = norm(block), norm(quote)
    absent, uncovered, absent_state = [], [], []
    for name, variants in groups.items():
        if not present(variants, bn):
            if name in _STATE:
                absent_state.append(name)
            else:
                absent.append(name)
        elif not present(variants, qn):
            uncovered.append(name)
    part_terms = [g for n, g in groups.items() if n not in _STATE]
    hit_rows = [
        ln.strip()
        for ln in block.splitlines()
        if ln.strip() and any(present(g, norm(ln)) for g in part_terms)
    ]
    return absent, uncovered, hit_rows, absent_state


def uncovered_rows(hit_rows: list[str], quote: str) -> list[str]:
    """命中的行里，哪些没进引文——这是"窗口开错了"最直接的证据。"""
    qn = norm(quote)
    return [ln for ln in hit_rows if norm(ln) and norm(ln) not in qn]


def search_elsewhere(chunks: dict[str, dict], terms: list[str], src: dict) -> None:
    """关键证据不在这一块——那就告诉你它在哪一块。"""
    useful = [t for t in terms if len(norm(t)) > 1 and not norm(t).isdigit()]
    if not useful:
        return
    print("\n[旁证] 这些词在别处出现过（同手册优先），可作换块/改引用的线索：")
    for term in useful[:3]:
        hits = [
            row
            for row in chunks.values()
            if term in (row.get("text") or "") and row["chunk_id"] != src["chunk_id"]
        ]
        hits.sort(
            key=lambda r: (
                r["doc_id"] != src["doc_id"],
                -(r.get("text") or "").count(term),
            )
        )
        print(f"  「{term}」")
        if not hits:
            print("    全库都没有 —— 这个词不在这份手册里，别在这里找")
            continue
        for row in hits[:3]:
            preview = (row.get("text") or "").replace("\n", " ")[:46]
            print(f"    {row['chunk_id']}  ({len(row.get('text') or '')} 字)  {preview}")


def parse_chunk_id(chunk_id: str) -> dict:
    """拆 `doc:p30:table:48` → 各字段。页码段带 `p` 前缀，别直接 int 整段。"""
    parts = chunk_id.split(":")
    doc_id = parts[0] if parts else ""
    page = 0
    block_type = ""
    if len(parts) >= 3:
        page = int(parts[1].lstrip("pP") or 0)
        block_type = parts[2]
    return {
        "id": "-",
        "scenario": "-",
        "cause": "",
        "doc_id": doc_id,
        "page": page,
        "block_type": block_type,
        "figure_no": "",
        "chunk_id": chunk_id,
        "quote": "",
    }


def main() -> None:
    ap = argparse.ArgumentParser(description="单条引用的失败定位器")
    ap.add_argument("cid", nargs="?", help="清单编号，如 C06")
    ap.add_argument("--chunk", default=None, help="直接给 chunk_id")
    ap.add_argument("--cause", default="", help="配合 --chunk 的原因文本")
    ap.add_argument("--quote", default=None, help="覆盖引文（想验证别的引文时用）")
    ap.add_argument("--full", action="store_true", help="打印整块原文")
    args = ap.parse_args()

    if args.chunk:
        src = find_quote_by_chunk(args.chunk) or parse_chunk_id(args.chunk)
        if args.cause:
            src["cause"] = args.cause
    elif args.cid:
        rows = load_audit_rows()
        src = rows.get(args.cid.upper())
        if src is None:
            print(f"清单里没有 {args.cid}，可用：{' '.join(sorted(rows))}")
            return
    else:
        ap.error("给一个编号（C06）或 --chunk")

    if args.quote is not None:
        src["quote"] = args.quote

    chunks = load_chunks()
    row = chunks.get(src["chunk_id"])
    if row is None:
        print(f"❌ chunks.jsonl 里没有 {src['chunk_id']} —— 先确认 chunk_id 拼对了")
        return

    block = row.get("text") or ""
    symptoms = load_symptoms()
    focus = f"{src['cause']} {symptoms.get(src['scenario'], '')}".strip()

    print("=" * 78)
    print(f"{src['id']}  场景 {src['scenario']}  原因：{src['cause']}")
    print(f"症状：{symptoms.get(src['scenario'], '（评测集里没有这个场景）')}")
    print(
        f"文档 {src['doc_id']} p{src['page']}  块类型 {src['block_type']}"
        f"  图号 {src['figure_no'] or '-'}"
    )
    print(f"chunk {src['chunk_id']}  整块 {len(block)} 字，引文 {len(src['quote'])} 字")
    image = row.get("image_path") or ""
    if image:
        print(f"image {image}")
    print("=" * 78)

    # ① 页码
    print("\n① 页码对不对")
    page_text = pdf_page_text(src["doc_id"], src["page"])
    if page_text is None:
        print("    (跳过：找不到 PDF 或没装 pymupdf)")
    elif src["block_type"] == "figure":
        print(f"    figure 块：文本层比对无意义（p{src['page']} 有 {len(page_text)} 字）")
        print("    核对方式：开 data/figure_cache/<doc>/p<page>_*.png 看图，比 VLM 描述")
    elif not src["quote"]:
        print(f"    p{src['page']} 正文 {len(page_text)} 字，但没有引文可比对")
        print("    （用 --quote 贴一段，或给清单编号而不是 --chunk）")
    else:
        hit, total = window_hit_rate(page_text, src["quote"])
        ok = total and hit / total >= 0.5
        print(
            f"    p{src['page']} 正文 {len(page_text)} 字，"
            f"引文窗口命中 {hit}/{total} → {'OK' if ok else '可疑，先查页码'}"
        )
        if not ok:
            print(f"    该页开头：{page_text[:120].replace(chr(10), ' ')}")

    # ② 引文是怎么来的
    print("\n② 引文是怎么来的（跟当前代码重算对比）")
    qn, bn = norm(src["quote"]), norm(block)
    fresh = _excerpt(block, focus, QUOTE_BUDGET) if block else ""
    if not src["quote"]:
        print("    (这条没有引文可查：用 --chunk 时不会自动取引文)")
        print(f"    当前代码会摘出 {len(fresh)} 字，用 --quote 把它贴回来再判：")
        print("    " + fresh.replace("\n", " ")[:220])
    elif len(qn) >= len(bn):
        print("    整块都在引文里（没截断）→ 失败与长度无关，是内容问题")
    elif norm(fresh) == qn:
        print(f"    与当前代码重算一致（{len(fresh)} 字）→ 是 _excerpt 选的窗口")
        if bn.startswith(qn):
            print("    但窗口起点落在块首 —— 说明打分最高的行就在开头，窗口只能向右长")
    else:
        print(f"    与当前代码重算不同（代码给 {len(fresh)} 字）")
        print("    → 清单是旧代码/旧参数跑的；先重跑导出脚本，再判这条")

    # ③ 关键证据
    print("\n③ 关键证据在哪（按概念统计，一个概念有多种写法）")
    absent, uncovered, hit_rows, absent_state = check_terms(
        block, src["quote"], src["cause"]
    )
    groups = concepts(src["cause"])
    if groups:
        print("    原因里的概念：")
        for name, variants in groups.items():
            if present(variants, qn):
                mark = "✔引文内"
            elif present(variants, bn):
                mark = "✘窗口外"
            elif name in _STATE:
                mark = "·状态词"
            else:
                mark = "✘整块无"
            print(f"      {mark:8s} {name}  ← {' / '.join(variants[:3])}")
    if hit_rows:
        print(f"    整块里 {len(hit_rows)} 行命中部件词：")
        for ln in hit_rows[:5]:
            mark = "✔" if norm(ln) in qn else "✘"
            print(f"      {mark} {ln[:66]}")
    else:
        print("    整块里没有任何一行命中部件词")
    if uncovered:
        print(f"    ⚠️ 整块有、引文没覆盖：{uncovered}")
    if absent:
        print(f"    ⚠️ 部件词在整块里没有：{absent}")
    if absent_state:
        print(f"    （状态词 {absent_state} 不在原文里是正常的：手册写参数和限值，"
              "不写'失效/干涸'这类结论）")
    if not absent and not uncovered:
        print("    原因里的部件词全部落在引文内")

    # ④ 结论（线索，不是判决）
    print("\n④ 结论（线索，不是判决）")
    missing_rows = uncovered_rows(hit_rows, src["quote"])
    if src["block_type"] == "figure":
        print("    figure 块：③ 的词统计只说明 VLM 描述里提没提到该部件，判不了因果。")
        print("    要判 FAIL-FIGURE，必须开图核对部件名：")
        print(f"      {image or '（chunks.jsonl 里没有 image_path）'}")
        print("    判据：与图矛盾 = FAIL-FIGURE；描述不完整（如漏一半）= 不算图错，回到判因。")
        printed_figure = True
    else:
        printed_figure = False
        if page_text is not None and src["quote"]:
            hit, total = window_hit_rate(page_text, src["quote"])
            if total and hit / total < 0.5:
                print(f"    先查页码：引文只有 {hit}/{total} 个窗口在 p{src['page']} 上")
        if missing_rows:
            print(f"    疑似 A 类（窗口未覆盖）：有 {len(missing_rows)} 行命中没进引文，"
                  f"如 `{missing_rows[0][:40]}`")
        if absent:
            print(f"    疑似 C 类（判因引用错）：部件词 {absent[:4]} 不在这一块里")
            print("      例外：若缺的只是上位概念（如 C01 缺'油冷却器'但给了温度限值），"
                  "仍可能是 PASS-FORMAT，要人判")
        if not missing_rows and not absent:
            print("    线索干净：部件词都在引文里，这条的失败要到核对表备注里找原因")

    if absent and not printed_figure:
        search_elsewhere(chunks, absent, src)

    # 对照：代码现在会摘出什么
    if block and src["cause"] and norm(fresh) != qn:
        print(f"\n[当前代码会摘出] {len(fresh)} 字：")
        print("    " + fresh.replace("\n", " ")[:400])

    print("\n[清单里的引文]")
    print("    " + (src["quote"] or "（空）").replace("\n", " ")[:600])

    if args.full:
        print("\n[整块原文]")
        print(block)
    else:
        print(f"\n（整块 {len(block)} 字，加 --full 看全文）")


if __name__ == "__main__":
    main()
