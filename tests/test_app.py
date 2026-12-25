"""冒烟测试：python3 -m pytest tests -q（不调用真实识别服务）。"""
import io
import json
import os
import tempfile
from types import SimpleNamespace

os.environ["DATA_DIR"] = tempfile.mkdtemp()
os.environ["ANTHROPIC_API_KEY"] = "test-key"

from fastapi.testclient import TestClient  # noqa: E402
from PIL import Image  # noqa: E402

from app import extract  # noqa: E402
from app.main import app  # noqa: E402
from app.schema import empty_document  # noqa: E402

client = TestClient(app)
DEL_HEADERS = {"X-Delete-Password": "1234"}

NOTICE = empty_document("notice") | {
    "company": "一汽铸造有限公司无锡分公司", "form_code": "BG/D2-GD10-01",
    "doc_no": "T20261110", "title": "830-VP10 降合金试验", "date": "2026-11-10", "product": "830-VP10",
    "purpose": "因成本管控需要，对 830-VP10 缸盖进行合金含量调整试验",
    "changes": [
        {"product": "830-VP10", "parameter": "Cu", "before": "0.65-0.7%", "after": "0.25-0.30%", "quantity": "当日全部炉次 1电炉"},
        {"product": "830-VP10", "parameter": "Cr", "before": "", "after": "0.20-0.25%", "quantity": "当日全部炉次 1电炉"},
    ],
    "signoffs": [{"dept": "造型车间", "person": "已签字"}],
    "uncertain": ["审核: 手写签名无法辨认"],
}


def _fake_client(captured):
    def create(**kwargs):
        captured.update(kwargs)
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps(NOTICE, ensure_ascii=False))])
    messages = SimpleNamespace(create=create)
    return SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=messages))


def test_recognize_save_search_export(monkeypatch):
    captured = {}
    monkeypatch.setattr(extract.anthropic, "Anthropic", lambda **kw: _fake_client(captured))
    buf = io.BytesIO()
    Image.new("RGB", (3000, 2000), "white").save(buf, "JPEG")
    res = client.post("/api/recognize", data={"doc_type": "auto"},
                      files=[("files", ("scan.jpg", buf.getvalue(), "image/jpeg"))]).json()
    assert res["error"] is None
    assert res["data"]["changes"][1]["parameter"] == "Cr"
    # 大图被缩放后再发送，并使用结构化输出
    assert captured["messages"][0]["content"][0]["type"] == "image"
    assert captured["output_config"]["format"]["type"] == "json_schema"

    rec = client.post("/api/documents", json={"data": res["data"], "files": res["files"]}).json()
    assert rec["doc_no"] == "T20261110" and len(rec["files"]) == 1
    assert client.get(f"/api/files/{rec['files'][0]['id']}").status_code == 200

    assert len(client.get("/api/documents", params={"q": "Cr 0.20"}).json()) == 1
    assert client.get("/api/documents", params={"doc_type": "plan"}).json() == []
    assert client.get("/api/check-no", params={"doc_no": "T20261110"}).json()[0]["id"] == rec["id"]

    xlsx = client.get("/api/export")
    assert xlsx.status_code == 200 and xlsx.content[:2] == b"PK"

    assert client.delete(f"/api/documents/{rec['id']}", headers=DEL_HEADERS).json()["ok"]
    assert client.get(f"/api/files/{rec['files'][0]['id']}").status_code == 404


def test_docx_and_xlsx_extraction():
    import docx
    import openpyxl
    d = docx.Document()
    d.add_paragraph("通知")
    t = d.add_table(rows=2, cols=2)
    t.cell(0, 0).text, t.cell(0, 1).text = "变更前", "变更后"
    t.cell(1, 0).text, t.cell(1, 1).text = "Cu：0.65-0.7%", "Cu：0.25-0.30%"
    b = io.BytesIO(); d.save(b)
    text = extract.file_to_blocks(extract.UploadedFile("a.docx", b.getvalue()))[0]["text"]
    assert "变更前 | 变更后" in text and "Cu：0.25-0.30%" in text

    wb = openpyxl.Workbook(); ws = wb.active
    ws["A1"] = "P05缸盖平浇方案调试"; ws.merge_cells("A1:D1"); ws["A2"] = "件号"; ws["B2"] = "P05"
    b = io.BytesIO(); wb.save(b)
    text = extract.file_to_blocks(extract.UploadedFile("p.xlsx", b.getvalue()))[0]["text"]
    assert "[合并 A1:D1]" in text and "件号 | P05" in text


def test_manual_entry_requires_title_or_no():
    assert client.post("/api/documents", json={"data": empty_document("plan")}).status_code == 400


def test_ledger_trial_date_and_tracking():
    from app import ledger
    step = lambda seq, phase, content, dept, s, e: {"seq": seq, "phase": phase, "content": content,
                                                    "dept": dept, "start": s, "end": e, "note": ""}
    plan = empty_document("plan") | {"doc_no": "20261104", "title": "P05缸盖平浇方案调试", "steps": [
        step("1", "制芯", "盖底板砂芯不放冷铁。", "砂芯车间", "2026-11-11", "2026-11-11"),
        step("4", "造型-下芯-浇注", "浇注参数按重量200kg", "造型车间", "2026-11-11", "2026-11-12"),
        step("5", "清理", "送2件至解剖，优先用废品。", "清理车间", "2026-11-18", "2026-11-18"),
        step("7", "检验", "出全套性能检验报告。", "质保室", "2026-11-18", "2026-11-18")]}
    r = ledger.row({"id": 1, "data": plan})
    assert r["trial_date"] == "2026-11-11 ~ 2026-11-12"
    assert r["tracking"].splitlines() == ["清理：送2件至解剖，优先用废品。（清理车间，2026-11-18）",
                                          "检验：出全套性能检验报告。（质保室，2026-11-18）"]

    notice = empty_document("notice") | {"steps": [
        step("1", "", "按上述要求控制加料，记录炉次号", "造型车间", "2026-11-10", ""),
        step("2", "", "本体、试棒进行检测。", "质量室", "", "")]}
    r = ledger.row({"id": 2, "data": notice})
    assert r["trial_date"] == "2026-11-10"
    assert r["tracking"] == "质量室：本体、试棒进行检测。"

    rec = client.post("/api/documents", json={"data": plan | {"product": "P05"}}).json()
    rows = client.get("/api/ledger", params={"doc_type": "plan"}).json()
    assert rows[0]["product"] == "P05" and rows[0]["trial_date"] and rows[0]["created_at"] == rec["created_at"]
    x = client.get("/api/ledger/export", params={"doc_type": "plan"})
    assert x.status_code == 200 and x.content[:2] == b"PK"
    client.delete(f"/api/documents/{rec['id']}", headers=DEL_HEADERS)



def test_plan_doc_no_prefix_z():
    from app.schema import format_doc_no
    assert format_doc_no("20261104", "plan") == "Z20261104"
    assert format_doc_no("z20261104", "plan") == "Z20261104"
    assert format_doc_no("Z20261104", "plan") == "Z20261104"
    assert format_doc_no("T20261110", "notice") == "T20261110"
    assert format_doc_no("", "plan") == ""
    rec = client.post("/api/documents", json={"data": empty_document("plan") | {"doc_no": "20261104"}}).json()
    assert rec["doc_no"] == "Z20261104" and rec["data"]["doc_no"] == "Z20261104"
    assert client.get("/api/check-no", params={"doc_no": "20261104", "doc_type": "plan"}).json()[0]["id"] == rec["id"]
    client.delete(f"/api/documents/{rec['id']}", headers=DEL_HEADERS)



def test_production_qty_column():
    from app import ledger
    d = empty_document("notice") | {"production_qty": "3箱"}
    assert ledger.row({"id": 1, "data": d})["production_qty"] == "3箱"
    old = empty_document("notice") | {"changes": [
        {"product": "830-VP10", "parameter": "Cu", "before": "", "after": "", "quantity": "当日全部炉次 1电炉"},
        {"product": "830-VP10", "parameter": "Sn", "before": "", "after": "", "quantity": "当日全部炉次 1电炉"}]}
    assert ledger.row({"id": 2, "data": old})["production_qty"] == "当日全部炉次 1电炉"
    plan = empty_document("plan") | {"quantity": "6件"}
    assert ledger.row({"id": 3, "data": plan})["production_qty"] == "6件"


def test_old_record_without_new_field_exports():
    import json as _json
    from app import db
    old = empty_document("notice") | {"doc_no": "OLD1", "title": "旧记录"}
    old.pop("production_qty")
    with db.connect() as conn:
        conn.execute("INSERT INTO documents (doc_type, doc_no, title, date, product, data, files, created_at, updated_at)"
                     " VALUES ('notice','OLD1','旧记录','','',?,'[]','','')", (_json.dumps(old, ensure_ascii=False),))
    assert client.get("/api/export").status_code == 200
    assert client.get("/api/ledger/export", params={"doc_type": "notice"}).status_code == 200
    rec = [d for d in client.get("/api/documents").json() if d["doc_no"] == "OLD1"][0]
    assert rec["data"]["production_qty"] == ""
    client.delete(f"/api/documents/{rec['id']}", headers=DEL_HEADERS)



def test_frontend_and_backend_versions_match():
    import re
    from app import VERSION
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "static", "app.js"), encoding="utf-8").read()
    assert re.search(r"const APP_VERSION = '([^']+)'", js).group(1) == VERSION
    assert client.get("/api/status").json()["version"] == VERSION


def test_sort_by_doc_no():
    from app.db import sort_records
    recs = [{"doc_no": n, "date": ""} for n in ["T20261110", "Z20261104", "", "T20261102", "T2026112"]]
    assert [r["doc_no"] for r in sort_records(recs, "no_asc")] == ["T2026112", "T20261102", "Z20261104", "T20261110", ""]
    assert [r["doc_no"] for r in sort_records(recs, "no_desc")] == ["T20261110", "Z20261104", "T20261102", "T2026112", ""]
    ids = []
    for no in ["T3", "T10", "T2"]:
        ids.append(client.post("/api/documents", json={"data": empty_document("notice") | {"doc_no": no}}).json()["id"])
    got = [d["doc_no"] for d in client.get("/api/documents", params={"q": "T", "sort": "no_asc"}).json() if d["doc_no"] in ("T3", "T10", "T2")]
    assert got == ["T2", "T3", "T10"]
    for i in ids:
        client.delete(f"/api/documents/{i}", headers=DEL_HEADERS)


def test_tracking_calendar_and_check():
    step = lambda seq, phase, content, dept, s, e: {"seq": seq, "phase": phase, "content": content,
                                                    "dept": dept, "start": s, "end": e, "note": ""}
    plan = empty_document("plan") | {"doc_no": "Z1", "title": "计划", "steps": [
        step("4", "造型-浇注", "浇注", "造型车间", "2026-12-01", "2026-12-01"),
        step("5", "清理", "送2件至解剖", "清理车间", "2026-12-08", "2026-12-08"),
        step("7", "检验", "出性能报告", "质保室", "", "")]}
    rec = client.post("/api/documents", json={"data": plan}).json()
    items = [i for i in client.get("/api/tracking").json() if i["doc_id"] == rec["id"]]
    # 造型不是跟踪项；检验无日期时按试验日期，清理按计划日期
    assert [(i["category"], i["date"], i["date_source"]) for i in items] == [
        ("检验", "2026-12-01", "试验日期"), ("清理", "2026-12-08", "计划")]
    it = items[1]
    r = client.post("/api/tracking/check", json={"doc_id": rec["id"], "key": it["key"], "checked": True, "note": "合格"}).json()
    assert r["checked"] and r["checked_at"] and r["note"] == "合格"
    # 修改单据其他内容，点检记录保留
    plan["title"] = "计划（改）"
    client.put(f"/api/documents/{rec['id']}", json={"data": plan})
    again = [i for i in client.get("/api/tracking").json() if i["doc_id"] == rec["id"] and i["key"] == it["key"]][0]
    assert again["checked"] and again["note"] == "合格"
    # 取消点检
    assert not client.post("/api/tracking/check", json={"doc_id": rec["id"], "key": it["key"], "checked": False, "note": ""}).json()["checked"]
    client.delete(f"/api/documents/{rec['id']}", headers=DEL_HEADERS)



def test_upgrade_keeps_existing_data():
    """旧版本的数据库（没有 checks 表）升级后原有记录完好。"""
    import sqlite3
    import tempfile as _tf
    from app import db
    path = os.path.join(_tf.mkdtemp(), "records.db")
    conn = sqlite3.connect(path)
    conn.executescript("""CREATE TABLE documents (id INTEGER PRIMARY KEY AUTOINCREMENT, doc_type TEXT NOT NULL, doc_no TEXT,
        title TEXT, date TEXT, product TEXT, data TEXT NOT NULL, files TEXT NOT NULL DEFAULT '[]',
        created_at TEXT NOT NULL, updated_at TEXT NOT NULL);""")
    old = empty_document("notice") | {"doc_no": "T1", "title": "旧通知"}
    old.pop("production_qty")
    import json as _json
    conn.execute("INSERT INTO documents (doc_type, doc_no, title, date, product, data, created_at, updated_at)"
                 " VALUES ('notice','T1','旧通知','','',?,'x','x')", (_json.dumps(old, ensure_ascii=False),))
    conn.commit(); conn.close()
    saved = db.DB_PATH
    try:
        db.DB_PATH = path
        db.init()
        db.init()  # 重复启动也安全
        docs = db.search()
        assert len(docs) == 1 and docs[0]["title"] == "旧通知"
        assert db.get_checks() == {}
    finally:
        db.DB_PATH = saved


def test_pages_not_cached_by_browser():
    assert client.get("/app.js").headers["cache-control"] == "no-cache"
    assert client.get("/").headers["cache-control"] == "no-cache"


def test_batch_auto_recognize_independent_docs(monkeypatch):
    plan_doc = empty_document("plan") | {"doc_no": "20261201", "title": "P05缸盖试验计划", "date": "2026-12-01"}
    prompts = []

    def fake_create(**kwargs):
        text_block = next(b["text"] for b in kwargs["messages"][0]["content"] if b["type"] == "text")
        prompts.append(text_block)
        payload = plan_doc if "20261201_专项计划.png" in text_block else NOTICE
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))])

    messages = SimpleNamespace(create=fake_create)
    fake_client = SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=messages))
    monkeypatch.setattr(extract.anthropic, "Anthropic", lambda **kw: fake_client)

    buf = io.BytesIO()
    Image.new("RGB", (400, 300), "white").save(buf, "PNG")
    png = buf.getvalue()

    r1 = client.post("/api/recognize", data={"doc_type": "auto"},
                     files=[("files", ("T20261110_通知单.png", png, "image/png"))]).json()
    r2 = client.post("/api/recognize", data={"doc_type": "auto"},
                     files=[("files", ("20261201_专项计划.png", png, "image/png"))]).json()
    assert r1["error"] is None and r1["data"]["doc_type"] == "notice"
    assert r2["error"] is None and r2["data"]["doc_type"] == "plan" and r2["data"]["doc_no"] == "Z20261201"
    assert "T20261110_通知单.png" in prompts[0] and "20261201_专项计划.png" in prompts[1]

    d1 = client.post("/api/documents", json={"data": r1["data"], "files": r1["files"]}).json()
    d2 = client.post("/api/documents", json={"data": r2["data"], "files": r2["files"]}).json()
    assert d1["id"] != d2["id"] and d1["doc_type"] == "notice" and d2["doc_type"] == "plan"
    client.delete(f"/api/documents/{d1['id']}", headers=DEL_HEADERS)
    client.delete(f"/api/documents/{d2['id']}", headers=DEL_HEADERS)


def test_delete_requires_4_digit_password(monkeypatch):
    monkeypatch.delenv("DELETE_PASSWORD", raising=False)
    rec = client.post("/api/documents", json={"data": empty_document("notice") | {"doc_no": "DEL1", "title": "待删单据"}}).json()
    doc_id = rec["id"]

    # 未传密码、格式不对、密码错误均不能删除
    assert client.delete(f"/api/documents/{doc_id}").status_code == 403
    assert client.delete(f"/api/documents/{doc_id}", headers={"X-Delete-Password": "12"}).status_code == 400
    assert client.delete(f"/api/documents/{doc_id}", headers={"X-Delete-Password": "abcd"}).status_code == 400
    assert client.delete(f"/api/documents/{doc_id}", headers={"X-Delete-Password": "0000"}).status_code == 403
    assert client.get(f"/api/documents/{doc_id}").status_code == 200

    # 默认密码 1234 可正常删除
    assert client.delete(f"/api/documents/{doc_id}", headers={"X-Delete-Password": "1234"}).json()["ok"]
    assert client.get(f"/api/documents/{doc_id}").status_code == 404

    # 自定义 DELETE_PASSWORD 生效
    monkeypatch.setenv("DELETE_PASSWORD", "5678")
    rec2 = client.post("/api/documents", json={"data": empty_document("notice") | {"doc_no": "DEL2", "title": "自定义密码单据"}}).json()
    assert client.delete(f"/api/documents/{rec2['id']}", headers={"X-Delete-Password": "1234"}).status_code == 403
    assert client.delete(f"/api/documents/{rec2['id']}", headers={"X-Delete-Password": "5678"}).json()["ok"]


def test_image_auto_orient_and_manual_rotate(monkeypatch):
    # 1. 上传带 EXIF 旋转标记的图片时自动摆正保存
    img = Image.new("RGB", (200, 100), "white")
    exif = img.getexif()
    exif[0x0112] = 6  # 顺时针 90°
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    uploaded = client.post("/api/files", files=[("files", ("exif.jpg", buf.getvalue(), "image/jpeg"))]).json()
    saved_bytes = client.get(f"/api/files/{uploaded[0]['id']}").content
    with Image.open(io.BytesIO(saved_bytes)) as opened:
        assert opened.size == (100, 200)

    # 2. 识别返回 image_rotations 时自动旋转原图，且不污染单据 data
    payload = NOTICE | {"image_rotations": [90]}
    def fake_create(**kwargs):
        return SimpleNamespace(stop_reason="end_turn",
                               content=[SimpleNamespace(type="text", text=json.dumps(payload, ensure_ascii=False))])
    messages = SimpleNamespace(create=fake_create)
    fake_client = SimpleNamespace(messages=messages, beta=SimpleNamespace(messages=messages))
    monkeypatch.setattr(extract.anthropic, "Anthropic", lambda **kw: fake_client)

    buf2 = io.BytesIO()
    Image.new("RGB", (120, 240), "white").save(buf2, "JPEG")
    res = client.post("/api/recognize", data={"doc_type": "auto"},
                      files=[("files", ("sideways.jpg", buf2.getvalue(), "image/jpeg"))]).json()
    assert res["error"] is None
    assert res["rotated"] == 1
    assert "image_rotations" not in res["data"]
    fid = res["files"][0]["id"]
    with Image.open(io.BytesIO(client.get(f"/api/files/{fid}").content)) as opened:
        assert opened.size == (240, 120)

    # 3. 手动旋转接口
    assert client.post(f"/api/files/{fid}/rotate", json={"degrees": 45}).status_code == 400
    assert client.post(f"/api/files/{fid}/rotate", json={"degrees": 90}).json()["ok"]
    with Image.open(io.BytesIO(client.get(f"/api/files/{fid}").content)) as opened:
        assert opened.size == (120, 240)


def test_department_feedbacks_fixed_and_exported():
    import openpyxl
    from app.schema import FEEDBACK_DEPTS

    tpl = client.get("/api/template?doc_type=plan").json()
    assert [r["dept"] for r in tpl["feedbacks"]] == list(FEEDBACK_DEPTS)

    doc = empty_document("plan") | {
        "doc_no": "FB01",
        "title": "流转反馈测试",
        "feedbacks": [
            {"dept": "砂芯车间", "content": "已按新工艺制芯 1 箱，烘干 120min", "person": "刘爱慧", "date": "2026-12-25"},
            {"dept": "不存在的部门", "content": "应被忽略", "person": "", "date": ""},
        ],
    }
    rec = client.post("/api/documents", json={"data": doc}).json()
    fbs = rec["data"]["feedbacks"]
    assert [r["dept"] for r in fbs] == list(FEEDBACK_DEPTS)
    sx = next(r for r in fbs if r["dept"] == "砂芯车间")
    assert sx["content"] == "已按新工艺制芯 1 箱，烘干 120min" and sx["person"] == "刘爱慧" and sx["date"] == "2026-12-25"

    xlsx = client.get("/api/export")
    wb = openpyxl.load_workbook(io.BytesIO(xlsx.content))
    assert "流转信息反馈" in wb.sheetnames
    rows = list(wb["流转信息反馈"].iter_rows(values_only=True))
    assert any(r[4] == "砂芯车间" and "制芯 1 箱" in (r[5] or "") for r in rows[1:])

    client.delete(f"/api/documents/{rec['id']}", headers=DEL_HEADERS)


def test_merge_same_doc_no_pages():
    buf = io.BytesIO()
    Image.new("RGB", (200, 120), "white").save(buf, "PNG")
    png = buf.getvalue()
    f1 = client.post("/api/files", files=[("files", ("p1.png", png, "image/png"))]).json()
    f2 = client.post("/api/files", files=[("files", ("p2.png", png, "image/png"))]).json()

    page1 = empty_document("plan") | {
        "doc_no": "20261216",
        "title": "三一壳体试制专项计划",
        "product": "SLM005177315H",
        "steps": [
            {"seq": "1", "phase": "制芯", "content": "制芯工作", "dept": "砂芯车间", "start": "2026-12-22", "end": "2026-12-22", "note": ""},
        ],
        "remarks": "第一页备注",
    }
    page2 = empty_document("plan") | {
        "doc_no": "Z20261216",
        "title": "三一壳体试制专项计划",
        "purpose": "验证缩松改进方案",
        "steps": [
            {"seq": "1", "phase": "制芯", "content": "制芯工作", "dept": "砂芯车间", "start": "2026-12-22", "end": "2026-12-22", "note": ""},
            {"seq": "2", "phase": "清理", "content": "送检解剖", "dept": "清理车间", "start": "2026-12-24", "end": "2026-12-24", "note": ""},
        ],
        "remarks": "第二页补充说明",
    }

    rec = client.post("/api/documents", json={"data": page1, "files": f1}).json()
    merged = client.post(f"/api/documents/{rec['id']}/merge", json={"data": page2, "files": f2}).json()

    assert merged["id"] == rec["id"]
    assert merged["doc_no"] == "Z20261216"
    assert merged["data"]["purpose"] == "验证缩松改进方案"
    assert len(merged["data"]["steps"]) == 2
    assert [s["seq"] for s in merged["data"]["steps"]] == ["1", "2"]
    assert "第一页备注" in merged["data"]["remarks"] and "第二页补充说明" in merged["data"]["remarks"]
    assert len(merged["files"]) == 2
    assert [f["name"] for f in merged["files"]] == ["p1.png", "p2.png"]

    client.delete(f"/api/documents/{rec['id']}", headers=DEL_HEADERS)
