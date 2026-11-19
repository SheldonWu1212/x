"""通知单清单 / 专项计划清单：从已录入的单据中派生试验时间和需跟踪项。

- 试验时间：取负责部门为“造型车间”的步骤的时间（开始~完成，多条取最早开始到最晚完成）。
- 需跟踪项：计划内容（阶段）为清理、检验的步骤；通知单没有阶段列，
  则取负责部门为清理车间、质保室/质量室等检验部门的步骤。
"""

import re

TRIAL_DEPT = "造型"
TRACK_PHASE = ("清理", "检验", "检测")
TRACK_DEPT = ("清理", "质保", "质量", "检验", "理化")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")

COLUMNS = [
    ("doc_no", "编号"),
    ("title", "名称"),
    ("product", "产品件号"),
    ("production_qty", "生产数量"),
    ("purpose", "目的"),
    ("trial_date", "试验时间"),
    ("tracking", "需跟踪项"),
]


def trial_date(data: dict) -> str:
    starts, ends = [], []
    for s in data["steps"]:
        if TRIAL_DEPT not in s["dept"]:
            continue
        start, end = s["start"].strip(), s["end"].strip()
        if DATE_RE.match(start):
            starts.append(start)
        if DATE_RE.match(end):
            ends.append(end)
    if not starts and not ends:
        return ""
    first = min(starts or ends)
    last = max(ends or starts)
    return first if first == last else f"{first} ~ {last}"


def tracking_steps(data: dict) -> list[dict]:
    out = []
    for s in data["steps"]:
        phase, dept = s["phase"], s["dept"]
        if any(k in phase for k in TRACK_PHASE) or (not phase.strip() and any(k in dept for k in TRACK_DEPT)):
            out.append(s)
    return out


def format_tracking(steps: list[dict]) -> str:
    lines = []
    for s in steps:
        who = s["phase"] or s["dept"]
        when = s["end"] if DATE_RE.match(s["end"].strip()) else s["start"]
        line = f"{who}：{s['content'].strip()}"
        if s["phase"] and s["dept"]:
            line += f"（{s['dept']}"
            line += f"，{when}）" if DATE_RE.match(when.strip()) else "）"
        elif DATE_RE.match(when.strip()):
            line += f"（{when}）"
        lines.append(line)
    return "\n".join(lines)


def production_qty(data: dict) -> str:
    """优先用识别 / 录入的生产数量；旧记录没有时，通知单取变更表的“数量”，专项计划取“数量”。"""
    if data.get("production_qty", "").strip():
        return data["production_qty"].strip()
    if data["doc_type"] == "plan":
        return data["quantity"].strip()
    seen = []
    for c in data["changes"]:
        q = c["quantity"].strip()
        if q and q not in seen:
            seen.append(q)
    return "、".join(seen)


def row(doc: dict) -> dict:
    d = doc["data"]
    return {
        "id": doc["id"],
        "doc_type": d["doc_type"],
        "doc_no": d["doc_no"],
        "title": d["title"],
        "product": d["product"],
        "production_qty": production_qty(d),
        "purpose": d["purpose"],
        "trial_date": trial_date(d),
        "tracking": format_tracking(tracking_steps(d)),
    }


def rows(docs: list[dict]) -> list[dict]:
    out = [row(doc) for doc in docs]
    # 按试验时间倒序，没有试验时间的排在最后
    out.sort(key=lambda r: r["trial_date"] or "", reverse=True)
    return out
