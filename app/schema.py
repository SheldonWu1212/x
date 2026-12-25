"""通知单 / 专项计划 统一数据结构。

两类单据共用一套字段：通知单主要使用 changes（变更对照表），
专项计划主要使用 steps（工作计划）与 risks（风险识别）；用不到的字段留空即可。
"""

DOC_TYPES = {"notice": "通知单", "plan": "专项计划"}

FEEDBACK_DEPTS = (
    "精益智能制造室",
    "砂芯车间",
    "造型车间",
    "清理车间",
    "质量保证室",
    "采购室",
    "市场营销室",
)

_str = {"type": "string"}


def _obj(props: dict) -> dict:
    return {
        "type": "object",
        "properties": props,
        "required": list(props.keys()),
        "additionalProperties": False,
    }


CHANGE_ROW = _obj({
    "product": _str,     # 产品系列 / 件号
    "parameter": _str,   # 变更项，如 Cu、Sn、浇注时间
    "before": _str,      # 变更前
    "after": _str,       # 变更后
    "quantity": _str,    # 数量 / 范围，如“当日全部炉次 1电炉”
})

STEP_ROW = _obj({
    "seq": _str,         # 序号
    "phase": _str,       # 计划内容 / 阶段，如“制芯”“造型-下芯-浇注”
    "content": _str,     # 具体开展工作 / 过程内容
    "dept": _str,        # 负责部门 / 责任人
    "start": _str,       # 开始时间 / 时间节点 YYYY-MM-DD
    "end": _str,         # 完成时间 YYYY-MM-DD
    "note": _str,        # 说明 / 点检
})

RISK_ROW = _obj({
    "category": _str,    # 分类：安/消/环/能、质量、成本、生产
    "change": _str,      # 有无新增变化点
    "severity": _str,    # 严重程度
    "measure": _str,     # 临时预防措施
})

SIGNOFF_ROW = _obj({
    "dept": _str,        # 评审 / 会签部门
    "person": _str,      # 签字人（无法辨认写“已签字”，空白写“”）
})

FEEDBACK_ROW = _obj({
    "dept": _str,        # 反馈部门（固定 7 个）
    "content": _str,     # 追溯流转实际信息
    "person": _str,      # 填写人
    "date": _str,        # 反馈日期 YYYY-MM-DD
})

DOCUMENT_SCHEMA = _obj({
    "doc_type": {"type": "string", "enum": list(DOC_TYPES.keys())},
    "company": _str,         # 一汽铸造有限公司无锡分公司
    "form_code": _str,       # 表单编码，如 BG/D2-GD10-01
    "doc_no": _str,          # 编号
    "title": _str,           # 名称 / 标题
    "date": _str,            # 日期 YYYY-MM-DD
    "product": _str,         # 产品 / 件号
    "purpose": _str,         # 目的
    "requirement": _str,     # 试用要求 / 准备事项等总体说明
    "quantity": _str,        # 数量
    "production_qty": _str,  # 生产数量：X箱 / X包 / X件 等
    "status": _str,          # 状态（样件、小批 等）
    "issuing_dept": _str,    # 发放部门
    "author": _str,          # 经办 / 编制 / 工艺员
    "checker": _str,         # 校对
    "approver": _str,        # 审核 / 批准
    "changes": {"type": "array", "items": CHANGE_ROW},
    "steps": {"type": "array", "items": STEP_ROW},
    "risks": {"type": "array", "items": RISK_ROW},
    "signoffs": {"type": "array", "items": SIGNOFF_ROW},
    "feedbacks": {"type": "array", "items": FEEDBACK_ROW},
    "remarks": _str,         # 其他备注 / 评审意见
    "uncertain": {"type": "array", "items": _str},  # 识别不确定、需人工核对的字段说明
})


def _normalize_feedbacks(rows: list | None = None) -> list[dict]:
    by_dept = {}
    for row in rows or []:
        if not isinstance(row, dict):
            continue
        dept = str(row.get("dept") or "").strip()
        if dept:
            by_dept[dept] = {
                "dept": dept,
                "content": str(row.get("content") or ""),
                "person": str(row.get("person") or ""),
                "date": str(row.get("date") or ""),
            }
    return [
        by_dept.get(d, {"dept": d, "content": "", "person": "", "date": ""})
        for d in FEEDBACK_DEPTS
    ]


def empty_document(doc_type: str = "notice") -> dict:
    doc = {}
    for key, spec in DOCUMENT_SCHEMA["properties"].items():
        doc[key] = [] if spec["type"] == "array" else ""
    doc["doc_type"] = doc_type if doc_type in DOC_TYPES else "notice"
    doc["feedbacks"] = _normalize_feedbacks()
    return doc


def normalize(data: dict) -> dict:
    """补齐缺失字段并去掉多余字段，保证存储结构一致。"""
    base = empty_document(data.get("doc_type", "notice"))
    for key, spec in DOCUMENT_SCHEMA["properties"].items():
        if key == "feedbacks":
            base["feedbacks"] = _normalize_feedbacks(data.get("feedbacks"))
            continue
        if key not in data or data[key] is None:
            continue
        if spec["type"] == "array":
            item_spec = spec["items"]
            rows = []
            for row in data[key] or []:
                if item_spec["type"] == "object":
                    if not isinstance(row, dict):
                        continue
                    rows.append({k: str(row.get(k) or "") for k in item_spec["properties"]})
                else:
                    rows.append(str(row))
            base[key] = rows
        else:
            base[key] = str(data[key])
    if base["doc_type"] not in DOC_TYPES:
        base["doc_type"] = "notice"
    base["doc_no"] = format_doc_no(base["doc_no"], base["doc_type"])
    return base


PLAN_NO_PREFIX = "Z"


def format_doc_no(doc_no: str, doc_type: str) -> str:
    """专项计划编号统一加前缀 Z（已有 Z 的不重复加）。"""
    doc_no = doc_no.strip()
    if doc_type == "plan" and doc_no:
        if doc_no[0] in "zZ":
            doc_no = PLAN_NO_PREFIX + doc_no[1:]
        else:
            doc_no = PLAN_NO_PREFIX + doc_no
    return doc_no


def merge_documents(base: dict, extra: dict) -> dict:
    """将同一单据的另一页识别结果合并到 base 中（补齐空字段、追加不重复明细行）。"""
    a = normalize(base)
    b = normalize(extra)
    merged = {**a}

    append_text_keys = {"remarks", "requirement"}
    for key, spec in DOCUMENT_SCHEMA["properties"].items():
        if key == "doc_type":
            continue
        if key == "feedbacks":
            fb_map = {r["dept"]: r for r in b["feedbacks"]}
            merged["feedbacks"] = [
                r if (r["content"].strip() or r["person"].strip() or r["date"].strip())
                else fb_map.get(r["dept"], r)
                for r in a["feedbacks"]
            ]
            continue
        if spec["type"] == "string":
            va, vb = a[key].strip(), b[key].strip()
            if not va and vb:
                merged[key] = b[key]
            elif key in append_text_keys and va and vb and vb not in va:
                merged[key] = f"{va}\n{vb}"
        elif spec["type"] == "array":
            item_spec = spec["items"]
            if item_spec["type"] == "string":
                seen = {x.strip() for x in a[key]}
                merged[key] = list(a[key]) + [x for x in b[key] if x.strip() and x.strip() not in seen]
            elif key == "signoffs":
                rows = [dict(r) for r in a[key]]
                by_dept = {r["dept"].strip(): r for r in rows if r["dept"].strip()}
                for r in b[key]:
                    dept = r["dept"].strip()
                    person = r["person"].strip()
                    if dept and dept in by_dept:
                        if not by_dept[dept]["person"].strip() and person:
                            by_dept[dept]["person"] = r["person"]
                    elif dept or person:
                        rows.append(dict(r))
                        if dept:
                            by_dept[dept] = rows[-1]
                merged[key] = rows
            else:
                cols = list(item_spec["properties"].keys())
                sig = lambda row: tuple(row.get(c, "").strip() for c in cols)
                seen = {sig(r) for r in a[key]}
                rows = [dict(r) for r in a[key]]
                for r in b[key]:
                    s = sig(r)
                    if any(s) and s not in seen:
                        rows.append(dict(r))
                        seen.add(s)
                merged[key] = rows
    return normalize(merged)
