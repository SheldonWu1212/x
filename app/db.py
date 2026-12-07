import json
import os
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from .schema import normalize

DATA_DIR = os.environ.get("DATA_DIR", os.path.join(os.path.dirname(os.path.dirname(__file__)), "data"))
DB_PATH = os.path.join(DATA_DIR, "records.db")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")


def init():
    os.makedirs(UPLOAD_DIR, exist_ok=True)
    with connect() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS documents (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_type    TEXT NOT NULL,
            doc_no      TEXT,
            title       TEXT,
            date        TEXT,
            product     TEXT,
            data        TEXT NOT NULL,
            files       TEXT NOT NULL DEFAULT '[]',
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_documents_date ON documents(date);
        CREATE INDEX IF NOT EXISTS idx_documents_no ON documents(doc_no);
        -- 跟踪项点检记录（新增表，不影响已有单据数据）
        CREATE TABLE IF NOT EXISTS checks (
            doc_id      INTEGER NOT NULL,
            item_key    TEXT NOT NULL,
            checked     INTEGER NOT NULL DEFAULT 0,
            checked_at  TEXT NOT NULL DEFAULT '',
            note        TEXT NOT NULL DEFAULT '',
            PRIMARY KEY (doc_id, item_key)
        );
        """)
        # 历史专项计划编号补加前缀 Z
        from .schema import format_doc_no
        for r in conn.execute("SELECT id, doc_no, data FROM documents WHERE doc_type='plan'").fetchall():
            new_no = format_doc_no(r["doc_no"] or "", "plan")
            if new_no != (r["doc_no"] or ""):
                data = json.loads(r["data"])
                data["doc_no"] = new_no
                conn.execute("UPDATE documents SET doc_no=?, data=? WHERE id=?",
                             (new_no, json.dumps(data, ensure_ascii=False), r["id"]))


@contextmanager
def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def _now():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _row(r: sqlite3.Row) -> dict:
    return {
        "id": r["id"],
        "doc_type": r["doc_type"],
        "doc_no": r["doc_no"],
        "title": r["title"],
        "date": r["date"],
        "product": r["product"],
        "data": normalize(json.loads(r["data"])),  # 补齐后来新增的字段
        "files": json.loads(r["files"]),
        "created_at": r["created_at"],
        "updated_at": r["updated_at"],
    }


def _cols(data: dict) -> tuple:
    return (data["doc_type"], data["doc_no"].strip(), data["title"].strip(),
            data["date"].strip(), data["product"].strip(),
            json.dumps(data, ensure_ascii=False))


def create(data: dict, files: list) -> dict:
    now = _now()
    with connect() as conn:
        cur = conn.execute(
            "INSERT INTO documents (doc_type, doc_no, title, date, product, data, files, created_at, updated_at)"
            " VALUES (?,?,?,?,?,?,?,?,?)",
            (*_cols(data), json.dumps(files, ensure_ascii=False), now, now))
        return get(cur.lastrowid, conn)


def update(doc_id: int, data: dict, files: list) -> dict | None:
    with connect() as conn:
        cur = conn.execute(
            "UPDATE documents SET doc_type=?, doc_no=?, title=?, date=?, product=?, data=?, files=?, updated_at=?"
            " WHERE id=?",
            (*_cols(data), json.dumps(files, ensure_ascii=False), _now(), doc_id))
        if cur.rowcount == 0:
            return None
        return get(doc_id, conn)


def get(doc_id: int, conn=None) -> dict | None:
    if conn is None:
        with connect() as c:
            return get(doc_id, c)
    r = conn.execute("SELECT * FROM documents WHERE id=?", (doc_id,)).fetchone()
    return _row(r) if r else None


def delete(doc_id: int) -> dict | None:
    with connect() as conn:
        doc = get(doc_id, conn)
        if doc:
            conn.execute("DELETE FROM documents WHERE id=?", (doc_id,))
            conn.execute("DELETE FROM checks WHERE doc_id=?", (doc_id,))
        return doc


SORTS = ("no_desc", "no_asc", "date_desc", "date_asc")


def no_key(doc_no: str) -> tuple:
    """编号自然排序：先比数字部分（20261104 < 20261110），再比前缀字母。"""
    nums = tuple(int(n) for n in re.findall(r"\d+", doc_no or ""))
    return (nums, (doc_no or "").upper())


def sort_records(records: list[dict], sort: str = "no_desc", no=lambda r: r["doc_no"], date=lambda r: r["date"]) -> list[dict]:
    """排序；编号或日期为空的记录始终排在最后。"""
    if sort not in SORTS:
        sort = "no_desc"
    field, direction = sort.split("_")
    getter = no if field == "no" else date
    key = no_key if field == "no" else (lambda v: v or "")
    filled = [r for r in records if (getter(r) or "").strip()]
    empty = [r for r in records if not (getter(r) or "").strip()]
    filled.sort(key=lambda r: key(getter(r)), reverse=(direction == "desc"))
    return filled + empty


def search(q: str = "", doc_type: str = "", date_from: str = "", date_to: str = "", sort: str = "no_desc") -> list[dict]:
    sql = "SELECT * FROM documents WHERE 1=1"
    args: list = []
    if doc_type:
        sql += " AND doc_type=?"
        args.append(doc_type)
    if date_from:
        sql += " AND date>=?"
        args.append(date_from)
    if date_to:
        sql += " AND date<=?"
        args.append(date_to)
    for word in q.split():
        # data 中保存的是 ensure_ascii=False 的 JSON，可直接对中文做模糊匹配
        sql += " AND data LIKE ?"
        args.append(f"%{word}%")
    sql += " ORDER BY id DESC"
    with connect() as conn:
        return sort_records([_row(r) for r in conn.execute(sql, args).fetchall()], sort)


def find_by_no(doc_no: str, exclude_id: int | None = None) -> list[dict]:
    if not doc_no.strip():
        return []
    with connect() as conn:
        rows = conn.execute("SELECT * FROM documents WHERE doc_no=? AND id IS NOT ?",
                            (doc_no.strip(), exclude_id)).fetchall()
        return [_row(r) for r in rows]


def file_in_use(file_id: str) -> bool:
    with connect() as conn:
        return conn.execute("SELECT 1 FROM documents WHERE files LIKE ?", (f'%"{file_id}"%',)).fetchone() is not None


def get_checks() -> dict:
    with connect() as conn:
        return {(r["doc_id"], r["item_key"]): {"checked": bool(r["checked"]), "checked_at": r["checked_at"], "note": r["note"]}
                for r in conn.execute("SELECT * FROM checks").fetchall()}


def set_check(doc_id: int, item_key: str, checked: bool, note: str) -> dict:
    checked_at = _now() if checked else ""
    with connect() as conn:
        conn.execute(
            "INSERT INTO checks (doc_id, item_key, checked, checked_at, note) VALUES (?,?,?,?,?)"
            " ON CONFLICT(doc_id, item_key) DO UPDATE SET checked=excluded.checked,"
            " checked_at=CASE WHEN excluded.checked=checks.checked AND checks.checked=1 THEN checks.checked_at ELSE excluded.checked_at END,"
            " note=excluded.note",
            (doc_id, item_key, int(checked), checked_at, note))
        r = conn.execute("SELECT * FROM checks WHERE doc_id=? AND item_key=?", (doc_id, item_key)).fetchone()
        return {"checked": bool(r["checked"]), "checked_at": r["checked_at"], "note": r["note"]}
