import io
import os
import re
import secrets
import uuid
from datetime import datetime
from urllib.parse import quote

from fastapi import FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import VERSION, db, ledger
from .extract import (
    IMAGE_EXT, RecognitionError, UploadedFile, api_configured,
    fix_exif_orientation, provider, provider_model, recognize_with_rotations, rotate_image_file,
)
from .schema import DOC_TYPES, empty_document, format_doc_no, merge_documents, normalize

STATIC_DIR = os.path.join(os.path.dirname(__file__), "static")
MAX_UPLOAD_BYTES = 30 * 1024 * 1024

app = FastAPI(title="技术通知平台")


@app.middleware("http")
async def no_browser_cache(request, call_next):
    """网页文件每次都向服务器确认是否有新版本，避免更新后浏览器还显示旧页面。"""
    response = await call_next(request)
    if not request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-cache"
    return response
db.init()


class FileRef(BaseModel):
    id: str
    name: str


class DocumentIn(BaseModel):
    data: dict
    files: list[FileRef] = []


def _clean_files(files: list[FileRef]) -> list[dict]:
    out = []
    for f in files:
        path = os.path.join(db.UPLOAD_DIR, os.path.basename(f.id))
        if os.path.basename(f.id) == f.id and os.path.exists(path):
            out.append({"id": f.id, "name": f.name})
    return out


@app.get("/api/status")
def status():
    return {"version": VERSION, "recognition": api_configured(), "provider": provider(), "model": provider_model(), "doc_types": DOC_TYPES}


@app.get("/api/template")
def template(doc_type: str = "notice"):
    return empty_document(doc_type)


def _save_upload(f: UploadFile) -> tuple[dict, UploadedFile]:
    content = f.file.read()
    if len(content) > MAX_UPLOAD_BYTES:
        raise HTTPException(400, f"{f.filename} 超过 30MB")
    ext = os.path.splitext(f.filename or "")[1].lower()
    content = fix_exif_orientation(content, ext)
    file_id = uuid.uuid4().hex + ext
    with open(os.path.join(db.UPLOAD_DIR, file_id), "wb") as out:
        out.write(content)
    return {"id": file_id, "name": f.filename}, UploadedFile(f.filename or file_id, content)


@app.post("/api/recognize")
def api_recognize(files: list[UploadFile] = File(...), doc_type: str = Form("auto")):
    saved, uploads = [], []
    for f in files:
        meta, up = _save_upload(f)
        saved.append(meta)
        uploads.append(up)

    rotated = 0
    try:
        data, rotations = recognize_with_rotations(uploads, doc_type)
        error = None
        image_files = [m for m in saved if os.path.splitext(m["id"])[1].lower() in IMAGE_EXT]
        for meta, deg in zip(image_files, rotations):
            if deg in (90, 180, 270) and rotate_image_file(os.path.join(db.UPLOAD_DIR, meta["id"]), deg):
                rotated += 1
    except RecognitionError as e:
        data = empty_document(doc_type if doc_type in DOC_TYPES else "notice")
        error = str(e)
    duplicates = [{"id": d["id"], "title": d["title"]} for d in db.find_by_no(data["doc_no"])]
    return {"data": data, "files": saved, "error": error, "duplicates": duplicates, "rotated": rotated}


@app.post("/api/files")
def upload_files(files: list[UploadFile] = File(...)):
    """仅上传附件（手工录入时附原件）。"""
    return [_save_upload(f)[0] for f in files]


class RotateIn(BaseModel):
    degrees: int


@app.post("/api/files/{file_id}/rotate")
def rotate_file(file_id: str, body: RotateIn):
    if os.path.basename(file_id) != file_id:
        raise HTTPException(404)
    path = os.path.join(db.UPLOAD_DIR, file_id)
    if not os.path.exists(path):
        raise HTTPException(404, "文件不存在")
    if os.path.splitext(file_id)[1].lower() not in IMAGE_EXT:
        raise HTTPException(400, "该文件不是图片")
    if body.degrees % 360 not in (90, 180, 270):
        raise HTTPException(400, "旋转角度须为 90 / 180 / 270")
    if not rotate_image_file(path, body.degrees):
        raise HTTPException(400, "不支持旋转该图片格式")
    return {"ok": True}


@app.get("/api/files/{file_id}")
def get_file(file_id: str, download: bool = False, name: str = ""):
    if os.path.basename(file_id) != file_id:
        raise HTTPException(404)
    path = os.path.join(db.UPLOAD_DIR, file_id)
    if not os.path.exists(path):
        raise HTTPException(404, "文件不存在")
    headers = {"Cache-Control": "no-cache"}
    if download:
        return FileResponse(path, filename=name or file_id, headers=headers)
    return FileResponse(path, headers=headers)


@app.get("/api/documents")
def list_documents(q: str = "", doc_type: str = "", date_from: str = "", date_to: str = "", sort: str = "no_desc"):
    return db.search(q, doc_type, date_from, date_to, sort)


@app.get("/api/documents/{doc_id}")
def get_document(doc_id: int):
    doc = db.get(doc_id)
    if not doc:
        raise HTTPException(404, "记录不存在")
    return doc


def _validate(data: dict) -> dict:
    data = normalize(data)
    if not data["title"].strip() and not data["doc_no"].strip():
        raise HTTPException(400, "编号和名称至少填写一项")
    return data


@app.post("/api/documents")
def create_document(body: DocumentIn):
    data = _validate(body.data)
    return db.create(data, _clean_files(body.files))


@app.put("/api/documents/{doc_id}")
def update_document(doc_id: int, body: DocumentIn):
    data = _validate(body.data)
    doc = db.update(doc_id, data, _clean_files(body.files))
    if not doc:
        raise HTTPException(404, "记录不存在")
    return doc


@app.post("/api/documents/{doc_id}/merge")
def merge_document(doc_id: int, body: DocumentIn):
    """将同编号多页的识别数据与原件合并到已有单据。"""
    existing = db.get(doc_id)
    if not existing:
        raise HTTPException(404, "记录不存在")
    merged_data = merge_documents(existing["data"], body.data)
    existing_ids = {f["id"] for f in existing["files"]}
    merged_files = list(existing["files"]) + [f for f in _clean_files(body.files) if f["id"] not in existing_ids]
    return db.update(doc_id, merged_data, merged_files)


def _delete_password() -> str:
    return (os.environ.get("DELETE_PASSWORD") or "1234").strip() or "1234"


@app.delete("/api/documents/{doc_id}")
def delete_document(doc_id: int, x_delete_password: str = Header(default="")):
    pwd = x_delete_password.strip()
    if not pwd:
        raise HTTPException(403, "请输入 4 位数字删除密码")
    if not re.fullmatch(r"\d{4}", pwd):
        raise HTTPException(400, "删除密码须为 4 位数字")
    if not secrets.compare_digest(pwd, _delete_password()):
        raise HTTPException(403, "删除密码错误")
    doc = db.delete(doc_id)
    if not doc:
        raise HTTPException(404, "记录不存在")
    for f in doc["files"]:
        if not db.file_in_use(f["id"]):
            try:
                os.remove(os.path.join(db.UPLOAD_DIR, f["id"]))
            except OSError:
                pass
    return {"ok": True}


@app.get("/api/check-no")
def check_no(doc_no: str, doc_type: str = "", exclude_id: int | None = None):
    doc_no = format_doc_no(doc_no, doc_type)
    return [{"id": d["id"], "title": d["title"]} for d in db.find_by_no(doc_no, exclude_id)]


@app.get("/api/export")
def export(q: str = "", doc_type: str = "", date_from: str = "", date_to: str = "", sort: str = "no_desc"):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill

    docs = db.search(q, doc_type, date_from, date_to, sort)
    wb = Workbook()
    sheets = {
        "单据汇总": ["类型", "编号", "名称", "日期", "产品/件号", "生产数量", "目的", "试用要求/说明", "数量", "状态",
                 "发放部门", "经办/编制", "校对", "审核", "备注", "录入时间"],
        "变更明细": ["类型", "编号", "名称", "日期", "产品", "变更项", "变更前", "变更后", "数量/范围"],
        "工作计划": ["类型", "编号", "名称", "日期", "序号", "计划内容", "具体工作", "负责部门", "开始时间", "完成时间", "说明"],
        "流转信息反馈": ["类型", "编号", "名称", "日期", "部门", "信息记录反馈", "填写人", "反馈日期"],
        "风险识别": ["编号", "名称", "分类", "变化点", "严重程度", "临时预防措施"],
        "评审会签": ["编号", "名称", "部门", "签字人"],
    }
    ws_map = {}
    for i, (name, header) in enumerate(sheets.items()):
        ws = wb.active if i == 0 else wb.create_sheet()
        ws.title = name
        ws.append(header)
        for cell in ws[1]:
            cell.font = Font(bold=True)
            cell.fill = PatternFill("solid", fgColor="DDE6F0")
        ws_map[name] = ws

    for doc in docs:
        d = doc["data"]
        t = DOC_TYPES.get(d["doc_type"], d["doc_type"])
        head = [t, d["doc_no"], d["title"], d["date"]]
        ws_map["单据汇总"].append(head + [d["product"], d["production_qty"], d["purpose"], d["requirement"], d["quantity"], d["status"],
                                     d["issuing_dept"], d["author"], d["checker"], d["approver"], d["remarks"],
                                     doc["created_at"]])
        for r in d["changes"]:
            ws_map["变更明细"].append(head + [r["product"], r["parameter"], r["before"], r["after"], r["quantity"]])
        for r in d["steps"]:
            ws_map["工作计划"].append(head + [r["seq"], r["phase"], r["content"], r["dept"], r["start"], r["end"], r["note"]])
        for r in d["feedbacks"]:
            if r["content"].strip() or r["person"].strip() or r["date"].strip():
                ws_map["流转信息反馈"].append(head + [r["dept"], r["content"], r["person"], r["date"]])
        for r in d["risks"]:
            ws_map["风险识别"].append([d["doc_no"], d["title"], r["category"], r["change"], r["severity"], r["measure"]])
        for r in d["signoffs"]:
            ws_map["评审会签"].append([d["doc_no"], d["title"], r["dept"], r["person"]])

    for ws in ws_map.values():
        for col in ws.columns:
            width = max((len(str(c.value or "")) for c in col), default=4)
            ws.column_dimensions[col[0].column_letter].width = min(max(8, width * 1.6), 60)
            for c in col[1:]:
                c.alignment = Alignment(wrap_text=True, vertical="top")
        ws.freeze_panes = "A2"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"通知单与专项计划_{datetime.now():%Y%m%d}.xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


@app.get("/api/ledger")
def get_ledger(doc_type: str = "notice", q: str = "", date_from: str = "", date_to: str = "", sort: str = "no_desc"):
    if doc_type not in DOC_TYPES:
        raise HTTPException(400, "类型错误")
    return ledger.rows(db.search(q, doc_type, date_from, date_to), sort)


@app.get("/api/ledger/export")
def export_ledger(doc_type: str = "notice", q: str = "", date_from: str = "", date_to: str = "", sort: str = "no_desc"):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    rows = get_ledger(doc_type, q, date_from, date_to, sort)
    name = f"{DOC_TYPES[doc_type]}清单"
    wb = Workbook()
    ws = wb.active
    ws.title = name
    headers = ["序号"] + [label for _, label in ledger.COLUMNS]
    widths = [6, 14, 28, 14, 16, 40, 24, 60]
    ws.append([name])
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=len(headers))
    ws["A1"].font = Font(bold=True, size=14)
    ws["A1"].alignment = Alignment(horizontal="center")
    ws.append(headers)
    for i, r in enumerate(rows, 1):
        ws.append([i] + [r[key] for key, _ in ledger.COLUMNS])
    thin = Side(style="thin", color="999999")
    for row_cells in ws.iter_rows(min_row=2):
        for c in row_cells:
            c.border = Border(left=thin, right=thin, top=thin, bottom=thin)
            c.alignment = Alignment(wrap_text=True, vertical="top")
    for c in ws[2]:
        c.font = Font(bold=True)
        c.fill = PatternFill("solid", fgColor="DDE6F0")
    for i, w in enumerate(widths):
        ws.column_dimensions[chr(65 + i)].width = w
    ws.freeze_panes = "A3"

    buf = io.BytesIO()
    wb.save(buf)
    buf.seek(0)
    filename = f"{name}_{datetime.now():%Y%m%d}.xlsx"
    return StreamingResponse(
        buf, media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{quote(filename)}"})


class CheckIn(BaseModel):
    doc_id: int
    key: str
    checked: bool
    note: str = ""


@app.get("/api/tracking")
def get_tracking(doc_type: str = ""):
    return ledger.tracking_items(db.search(doc_type=doc_type), db.get_checks())


@app.post("/api/tracking/check")
def set_tracking_check(body: CheckIn):
    if not db.get(body.doc_id):
        raise HTTPException(404, "记录不存在")
    return db.set_check(body.doc_id, body.key, body.checked, body.note.strip())


app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
