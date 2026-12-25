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
        "created_at": doc.get("created_at", ""),
    }


def rows(docs: list[dict], sort: str = "no_desc") -> list[dict]:
    from .db import sort_records
    # 日期排序按试验时间
    return sort_records([row(doc) for doc in docs], sort, date=lambda r: r["trial_date"])


# ---------- 跟踪点检日历 ----------

def item_key(step: dict) -> str:
    """跟踪项标识：由环节、部门、内容生成，单据其他内容修改不影响点检记录。"""
    import hashlib
    raw = f"{step['phase'].strip()}|{step['dept'].strip()}|{step['content'].strip()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:12]


def tracking_items(docs: list[dict], checks: dict) -> list[dict]:
    """每个需跟踪项一条：日期取该项的完成时间，其次开始时间；都没有时用试验日期。"""
    items = []
    for doc in docs:
        d = doc["data"]
        trial = trial_date(d).split(" ~ ")[0]
        for s in tracking_steps(d):
            end, start = s["end"].strip(), s["start"].strip()
            if DATE_RE.match(end):
                date, source = end, "计划"
            elif DATE_RE.match(start):
                date, source = start, "计划"
            elif trial:
                date, source = trial, "试验日期"
            else:
                date, source = "", ""
            key = item_key(s)
            chk = checks.get((doc["id"], key), {"checked": False, "checked_at": "", "note": ""})
            items.append({
                "doc_id": doc["id"], "doc_type": d["doc_type"], "doc_no": d["doc_no"], "title": d["title"],
                "product": d["product"], "category": s["phase"].strip() or s["dept"].strip() or "跟踪",
                "dept": s["dept"].strip(), "content": s["content"].strip(),
                "date": date, "date_source": source, "key": key, **chk,
            })
    items.sort(key=lambda i: (i["date"] or "9999", i["doc_no"]))
    return items
