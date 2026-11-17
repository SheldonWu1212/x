"""把上传的扫描件 / 图片 / PDF / Word / Excel 识别为结构化单据数据。

识别由 Claude 视觉模型完成：图片和 PDF 直接作为图像/文档输入，
Word、Excel 先在本地提取文字和表格（Word 中嵌入的扫描图片也一并发送）。
"""

import base64
import io
import json
import os
import zipfile
from dataclasses import dataclass

import anthropic

from .schema import DOCUMENT_SCHEMA, normalize

MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
EFFORT = os.environ.get("CLAUDE_EFFORT", "medium")
# 模型因安全策略拒答时由服务端自动换用后备模型重试；设为 0 可关闭
ENABLE_FALLBACK = os.environ.get("CLAUDE_FALLBACK", "1") != "0"
FALLBACK_MODELS = {"claude-opus-5-5", "claude-opus-5", "claude-fable-5-1", "claude-fable-5-2", "claude-sonnet-5-5"}

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".tif", ".tiff"}
MAX_IMAGE_EDGE = 2400
MAX_IMAGE_BYTES = 4_500_000
MAX_PDF_BYTES = 30_000_000

SYSTEM_PROMPT = """你是铸造企业工艺技术室的单据录入员，负责把“通知单”和“专项计划”的扫描件、照片、Word/Excel 文件准确转录为结构化数据。

单据类型判断：
- 通知单（notice）：标题为“通知”，含“编号/日期/名称/内容”，常见“变更前/变更后/数量”对照表、“具体要求”表（序号/过程内容/负责部门/时间节点）、评审部门与评审人签字栏、发放部门/经办/审核。
- 专项计划（plan）：如“XX缸盖平浇方案调试”等试验计划表，含件号、试验目的、数量、状态、工艺员，按“序号/计划内容/具体开展工作/责任人/开始时间/完成时间”展开，带“风险识别”和“编制/校对/审核/会签”。

转录规则：
1. 忠实原文，不要改写、总结或补充原文没有的内容；数值、牌号、百分比、型号（如 830-VP10、VSK240、125*100*22-10P）逐字照抄。
2. 日期统一写成 YYYY-MM-DD；“26.11.11”表示 2026-11-11；“/”或空白写空字符串。
3. 通知单的变更对照表按“每个变更项一行”拆分：例如 Cu、Sn、Cr 各一行，product 和 quantity 每行都重复填写；原文“变更前”没有该项时 before 写空字符串。
4. 专项计划中一个“计划内容”下有多条“具体开展工作”时，每条单独一行，seq 和 phase 每行都重复填写，dept/start/end 按合并单元格的范围填到每一行；黄色高亮的“准备”行也作为一行（seq 留空）。
5. 通知单“具体要求”表的每一行也写入 steps：content 为过程内容（多行合并为一段，用分号或换行连接），dept 为负责部门，start 为时间节点。
6. 签字栏：signoffs 按部门逐个列出；手写签名能辨认就写姓名，辨认不出写“已签字”，空白写空字符串。审核等手写签名同理。
7. 原文中有但字段放不下的内容（例如红字提示、评审意见）写入 remarks 或对应步骤的 content。
8. 看不清或拿不准的地方照最可能的写，同时在 uncertain 中写明“字段: 原因”，方便人工核对。
9. 没有的字段一律写空字符串或空数组。"""


class RecognitionError(Exception):
    pass


@dataclass
class UploadedFile:
    filename: str
    content: bytes


def api_configured() -> bool:
    return bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))


# ---------- 各类文件转为 Claude 输入块 ----------

def _image_block(data: bytes) -> dict:
    from PIL import Image, ImageOps

    img = Image.open(io.BytesIO(data))
    passthrough = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "GIF": "image/gif"}
    orientation = img.getexif().get(0x0112, 1)
    if (img.format in passthrough and len(data) <= MAX_IMAGE_BYTES
            and max(img.size) <= MAX_IMAGE_EDGE and orientation == 1):
        # 尺寸合适的原图直接发送，避免截图类 PNG 被 JPEG 压缩后文字发虚
        return {"type": "image", "source": {"type": "base64", "media_type": passthrough[img.format],
                                            "data": base64.standard_b64encode(data).decode()}}
    img = ImageOps.exif_transpose(img)  # 手机照片按拍摄方向摆正
    if img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    if max(img.size) > MAX_IMAGE_EDGE:
        img.thumbnail((MAX_IMAGE_EDGE, MAX_IMAGE_EDGE))
    quality = 90
    while True:
        buf = io.BytesIO()
        img.save(buf, format="JPEG", quality=quality)
        if buf.tell() <= MAX_IMAGE_BYTES or quality <= 50:
            break
        quality -= 10
    return {
        "type": "image",
        "source": {"type": "base64", "media_type": "image/jpeg",
                   "data": base64.standard_b64encode(buf.getvalue()).decode()},
    }


def _pdf_block(data: bytes) -> dict:
    if len(data) > MAX_PDF_BYTES:
        raise RecognitionError("PDF 超过 30MB，请拆分后再上传")
    return {
        "type": "document",
        "source": {"type": "base64", "media_type": "application/pdf",
                   "data": base64.standard_b64encode(data).decode()},
    }


def _docx_blocks(data: bytes, filename: str) -> list[dict]:
    import docx
    from docx.table import Table
    from docx.text.paragraph import Paragraph

    document = docx.Document(io.BytesIO(data))
    lines: list[str] = []
    for child in document.element.body.iterchildren():
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            text = Paragraph(child, document).text.strip()
            if text:
                lines.append(text)
        elif tag == "tbl":
            table = Table(child, document)
            lines.append("[表格]")
            for row in table.rows:
                cells = []
                prev = None
                for cell in row.cells:
                    # 合并单元格在 python-docx 中会重复出现，相邻重复的只保留一次
                    if prev is not None and cell._tc is prev:
                        continue
                    prev = cell._tc
                    cells.append(cell.text.strip().replace("\n", " / "))
                lines.append(" | ".join(cells))
            lines.append("[表格结束]")
    for section in document.sections:
        for p in section.header.paragraphs:
            if p.text.strip():
                lines.insert(0, f"[页眉] {p.text.strip()}")

    blocks = []
    if any(line.strip() for line in lines):
        blocks.append({"type": "text",
                       "text": f"以下是 Word 文件《{filename}》提取出的文字和表格：\n" + "\n".join(lines)})

    # Word 里粘贴的扫描图片
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        media = [n for n in zf.namelist() if n.startswith("word/media/")
                 and os.path.splitext(n)[1].lower() in IMAGE_EXT]
        for name in media[:10]:
            try:
                blocks.append(_image_block(zf.read(name)))
            except Exception:
                continue
    if not blocks:
        raise RecognitionError(f"《{filename}》中没有读到文字或图片")
    return blocks


def _xlsx_blocks(data: bytes, filename: str) -> list[dict]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(data), data_only=True)
    parts = []
    for ws in wb.worksheets:
        merged = {}
        for rng in ws.merged_cells.ranges:
            merged[(rng.min_row, rng.min_col)] = f"[合并 {rng.coord}]"
        rows = []
        for row in ws.iter_rows():
            cells = []
            for cell in row:
                val = cell.value
                if val is None:
                    cells.append("")
                    continue
                text = str(val).strip().replace("\n", " / ")
                tag = merged.get((cell.row, cell.column))
                cells.append(f"{text}{tag}" if tag else text)
            while cells and cells[-1] == "":
                cells.pop()
            if cells:
                rows.append(f"R{row[0].row}: " + " | ".join(cells))
        if rows:
            parts.append(f"[工作表 {ws.title}]\n" + "\n".join(rows))
    if not parts:
        raise RecognitionError(f"《{filename}》中没有读到内容")
    return [{"type": "text",
             "text": f"以下是 Excel 文件《{filename}》的单元格内容（R行号: 各列用 | 分隔，"
                     f"[合并 A1:B2] 表示该值所在合并区域）：\n" + "\n\n".join(parts)}]


def file_to_blocks(f: UploadedFile) -> list[dict]:
    ext = os.path.splitext(f.filename)[1].lower()
    if ext in IMAGE_EXT:
        return [_image_block(f.content)]
    if ext == ".pdf":
        return [_pdf_block(f.content)]
    if ext in (".docx", ".docm"):
        return _docx_blocks(f.content, f.filename)
    if ext in (".xlsx", ".xlsm"):
        return _xlsx_blocks(f.content, f.filename)
    if ext in (".txt", ".md", ".csv"):
        return [{"type": "text", "text": f.content.decode("utf-8", errors="replace")}]
    if ext in (".doc", ".xls"):
        raise RecognitionError(f"暂不支持旧版 {ext} 格式，请在 Office/WPS 中另存为 {ext}x 后再上传，或直接拍照/扫描上传")
    raise RecognitionError(f"不支持的文件类型：{ext or f.filename}")


# ---------- 调用 Claude ----------

def recognize(files: list[UploadedFile], doc_type_hint: str = "auto") -> dict:
    if not files:
        raise RecognitionError("没有收到文件")
    if not api_configured():
        raise RecognitionError("服务器未配置 ANTHROPIC_API_KEY，无法自动识别，请手工录入")

    content: list[dict] = []
    for f in files:
        content.extend(file_to_blocks(f))

    hint = {
        "notice": "这是一份通知单。",
        "plan": "这是一份专项计划。",
    }.get(doc_type_hint, "请先判断这是通知单还是专项计划。")
    pages = "以上材料属于同一份单据（可能是多页）。" if len(files) > 1 else ""
    content.append({"type": "text", "text": f"{pages}{hint}请按规则完整转录为 JSON。"})

    client = anthropic.Anthropic(timeout=300)
    params = dict(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
        output_config={
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": DOCUMENT_SCHEMA},
        },
    )
    try:
        if ENABLE_FALLBACK and MODEL in FALLBACK_MODELS:
            response = client.beta.messages.create(
                betas=["server-side-fallback-2026-07-01"], fallbacks="default", **params)
        else:
            response = client.messages.create(**params)
    except anthropic.AuthenticationError:
        raise RecognitionError("API Key 无效，请检查 ANTHROPIC_API_KEY")
    except anthropic.PermissionDeniedError:
        raise RecognitionError("API Key 没有调用该模型的权限")
    except anthropic.RateLimitError:
        raise RecognitionError("调用太频繁，请稍后再试")
    except anthropic.BadRequestError as e:
        raise RecognitionError(f"识别请求被拒绝：{e.message}")
    except anthropic.APIStatusError as e:
        raise RecognitionError(f"识别服务出错（{e.status_code}），请稍后重试")
    except anthropic.APIConnectionError:
        raise RecognitionError("无法连接识别服务，请检查服务器网络")

    if response.stop_reason == "refusal":
        raise RecognitionError("模型拒绝处理该文件，请手工录入")
    if response.stop_reason == "max_tokens":
        raise RecognitionError("单据内容过长，识别被截断，请分页上传")
    text = next((b.text for b in response.content if b.type == "text"), "")
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        raise RecognitionError("识别结果格式异常，请重试")
    return normalize(data)
