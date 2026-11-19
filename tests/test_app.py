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

    assert client.delete(f"/api/documents/{rec['id']}").json()["ok"]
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
    assert rows[0]["product"] == "P05" and rows[0]["trial_date"]
    x = client.get("/api/ledger/export", params={"doc_type": "plan"})
    assert x.status_code == 200 and x.content[:2] == b"PK"
    client.delete(f"/api/documents/{rec['id']}")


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
    client.delete(f"/api/documents/{rec['id']}")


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
    client.delete(f"/api/documents/{rec['id']}")


def test_frontend_and_backend_versions_match():
    import re
    from app import VERSION
    js = open(os.path.join(os.path.dirname(__file__), "..", "app", "static", "app.js"), encoding="utf-8").read()
    assert re.search(r"const APP_VERSION = '([^']+)'", js).group(1) == VERSION
    assert client.get("/api/status").json()["version"] == VERSION
