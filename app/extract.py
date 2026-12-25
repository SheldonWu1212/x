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

# 识别服务：RECOGNIZER=claude / deepseek；不设置时按已配置的 Key 自动选择（两者都有时用 Claude）
MODEL = os.environ.get("CLAUDE_MODEL", "claude-opus-5-5")
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")  # deepseek-flash 支持图片输入
DEEPSEEK_BASE_URL = os.environ.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com")
MAX_PDF_PAGES = 10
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
9. 没有的字段一律写空字符串或空数组。
10. 生产数量（production_qty）：本次试验 / 生产安排的数量，原文常写作“X箱”“X包”“X件”“X炉”等，照原文写并保留单位，
    有多种说法时用“、”连接（如“1电炉、当日全部炉次”）；取样、检测用的数量（如“每包取1组试棒”“取1箱进行本体检测”）不是生产数量，
    不要填入；专项计划的“数量”（如“6件”）同时填入 production_qty；原文没写就留空。
11. 图片方向（image_rotations）：按上传图片的先后顺序，依次给出每张图片需要顺时针旋转多少度（只能是 0、90、180、270）才能使单据文字正向可读；已经是正的填 0；没有图片时填 []。"""

_RECOG_PROPS = {k: v for k, v in DOCUMENT_SCHEMA["properties"].items() if k != "feedbacks"}
RECOGNITION_SCHEMA = {
    **DOCUMENT_SCHEMA,
    "properties": {
        **_RECOG_PROPS,
        "image_rotations": {
            "type": "array",
            "items": {"type": "integer", "enum": [0, 90, 180, 270]},
        },
    },
    "required": [*_RECOG_PROPS.keys(), "image_rotations"],
}


class RecognitionError(Exception):
    pass


@dataclass
class UploadedFile:
    filename: str
    content: bytes


def provider() -> str:
    """当前使用的识别服务：'claude'、'deepseek'，未配置时返回 ''。"""
    has_claude = bool(os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN"))
    has_deepseek = bool(os.environ.get("DEEPSEEK_API_KEY"))
    choice = os.environ.get("RECOGNIZER", "").strip().lower()
    if choice == "deepseek":
        return "deepseek" if has_deepseek else ""
    if choice == "claude":
        return "claude" if has_claude else ""
    return "claude" if has_claude else ("deepseek" if has_deepseek else "")


def provider_model() -> str:
    return {"claude": MODEL, "deepseek": DEEPSEEK_MODEL}.get(provider(), "")


def api_configured() -> bool:
    return bool(provider())


# ---------- 各类文件转为 Claude 输入块 ----------

def _save_pil_image(img, fmt: str | None, buf_or_path) -> None:
    save_fmt = fmt if fmt in {"JPEG", "PNG", "WEBP", "BMP", "TIFF"} else "JPEG"
    if save_fmt == "JPEG" and img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    kwargs = {"quality": 92} if save_fmt in ("JPEG", "WEBP") else {}
    img.save(buf_or_path, format=save_fmt, **kwargs)


def fix_exif_orientation(data: bytes, ext: str) -> bytes:
    """若图片带有非 1 的 EXIF 旋转标记，按拍摄方向摆正并返回新字节；否则原样返回。"""
    if ext.lower() not in IMAGE_EXT or ext.lower() == ".gif":
        return data
    from PIL import Image, ImageOps
    try:
        img = Image.open(io.BytesIO(data))
        orientation = img.getexif().get(0x0112, 1)
        if orientation == 1:
            return data
        fmt = img.format
        img = ImageOps.exif_transpose(img)
        buf = io.BytesIO()
        _save_pil_image(img, fmt, buf)
        return buf.getvalue()
    except Exception:
        return data


def rotate_image_file(path: str, clockwise_deg: int) -> bool:
    """将磁盘上的图片文件顺时针旋转 90/180/270 度并覆写保存。"""
    deg = clockwise_deg % 360
    if deg not in (90, 180, 270):
        return False
    ext = os.path.splitext(path)[1].lower()
    if ext not in IMAGE_EXT or ext == ".gif":
        return False
    from PIL import Image, ImageOps
    transpose_map = {
        90: Image.Transpose.ROTATE_270,
        180: Image.Transpose.ROTATE_180,
        270: Image.Transpose.ROTATE_90,
    }
    with Image.open(path) as src:
        fmt = src.format
        img = ImageOps.exif_transpose(src)
        img = img.transpose(transpose_map[deg])
        tmp = path + ".rot.tmp"
        _save_pil_image(img, fmt, tmp)
    os.replace(tmp, path)
    return True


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


# ---------- 调用识别服务 ----------

def _user_prompt(files: list[UploadedFile], doc_type_hint: str) -> str:
    hint = {
        "notice": "这是一份通知单（doc_type 填 notice）。",
        "plan": "这是一份专项计划（doc_type 填 plan）。",
    }.get(doc_type_hint, "请先根据单据版式、标题和字段判断这是通知单（notice）还是专项计划（plan），再填入 doc_type。")
    pages = "以上材料属于同一份单据（可能是多页）。" if len(files) > 1 else ""
    names = "、".join(f.filename for f in files if f.filename)
    name_hint = f"文件名：{names}（仅供参考，以单据正文为准）。" if names else ""
    return f"{pages}{name_hint}{hint}请按规则完整转录为 JSON。"


def _parse_rotations(raw) -> list[int]:
    if isinstance(raw, (int, str)):
        raw = [raw]
    if not isinstance(raw, list):
        return []
    out = []
    for item in raw:
        try:
            deg = int(item) % 360
        except (TypeError, ValueError):
            deg = 0
        out.append(deg if deg in (0, 90, 180, 270) else 0)
    return out


def recognize_with_rotations(files: list[UploadedFile], doc_type_hint: str = "auto") -> tuple[dict, list[int]]:
    if not files:
        raise RecognitionError("没有收到文件")
    which = provider()
    if not which:
        raise RecognitionError("服务器未配置识别服务的 API Key，无法自动识别，请手工录入")

    content: list[dict] = []
    for f in files:
        content.extend(file_to_blocks(f))
    content.append({"type": "text", "text": _user_prompt(files, doc_type_hint)})

    text = _call_deepseek(content) if which == "deepseek" else _call_claude(content)
    try:
        data = json.loads(_strip_fence(text))
    except json.JSONDecodeError:
        raise RecognitionError("识别结果格式异常，请重试")
    if not isinstance(data, dict):
        raise RecognitionError("识别结果格式异常，请重试")
    rotations = _parse_rotations(data.get("image_rotations"))
    return normalize(data), rotations


def recognize(files: list[UploadedFile], doc_type_hint: str = "auto") -> dict:
    return recognize_with_rotations(files, doc_type_hint)[0]


def _strip_fence(text: str) -> str:
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        text = text.rsplit("```", 1)[0]
    return text


# ----- Claude -----

def _call_claude(content: list[dict]) -> str:
    client = anthropic.Anthropic(timeout=300)
    params = dict(
        model=MODEL,
        max_tokens=16000,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": content}],
        output_config={
            "effort": EFFORT,
            "format": {"type": "json_schema", "schema": RECOGNITION_SCHEMA},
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
    return next((b.text for b in response.content if b.type == "text"), "")


# ----- DeepSeek（OpenAI 兼容接口）-----

def _json_template() -> str:
    """DeepSeek 的 JSON 模式不校验结构，把字段模板写进提示词。"""
    def sample(spec):
        if spec["type"] == "array":
            item = spec["items"]
            if item["type"] == "object":
                return [sample(item)]
            if item["type"] == "integer":
                return [0]
            return ["字段: 原因"]
        if spec["type"] == "object":
            return {k: sample(v) for k, v in spec["properties"].items()}
        if "enum" in spec:
            return " 或 ".join(str(x) for x in spec["enum"])
        return ""
    return json.dumps(sample(RECOGNITION_SCHEMA), ensure_ascii=False, indent=1)


FIELD_GUIDE = """字段含义：doc_type 单据类型（notice 通知单 / plan 专项计划）；company 公司；form_code 表单编码；doc_no 编号；
title 名称；date 日期；product 产品或件号；purpose 目的；requirement 试用要求或准备事项；quantity 数量；status 状态；
production_qty 生产数量（X箱/X包/X件，不含取样检测数量）；issuing_dept 发放部门；author 经办/编制/工艺员；checker 校对；approver 审核；
changes 变更对照（product 产品, parameter 变更项, before 变更前, after 变更后, quantity 数量/范围）；
steps 工作计划或具体要求（seq 序号, phase 计划内容, content 具体工作/过程内容, dept 负责部门/责任人, start 开始时间/时间节点, end 完成时间, note 说明/点检）；
risks 风险识别（category 分类, change 有无新增变化点, severity 严重程度, measure 临时预防措施）；
signoffs 评审/会签（dept 部门, person 签字人）；remarks 备注/评审意见；uncertain 需人工核对的内容；
image_rotations 每张上传图片需要顺时针旋转的角度数组（0/90/180/270，已正填 0，无图片填 []）。"""


def _to_openai_parts(content: list[dict]) -> list[dict]:
    parts = []
    for block in content:
        if block["type"] == "text":
            parts.append({"type": "text", "text": block["text"]})
        elif block["type"] == "image":
            src = block["source"]
            parts.append({"type": "image_url",
                          "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}})
        elif block["type"] == "document":
            parts.extend(_pdf_to_parts(base64.standard_b64decode(block["source"]["data"])))
    return parts


def _pdf_to_parts(data: bytes) -> list[dict]:
    """DeepSeek 不接收 PDF：有文字层的页取文字，扫描页渲染成图片。"""
    import fitz  # PyMuPDF

    parts = []
    with fitz.open(stream=data, filetype="pdf") as pdf:
        if pdf.page_count > MAX_PDF_PAGES:
            raise RecognitionError(f"PDF 超过 {MAX_PDF_PAGES} 页，请拆分后再上传")
        for i, page in enumerate(pdf, 1):
            text = page.get_text().strip()
            if len(text) > 50:
                parts.append({"type": "text", "text": f"[PDF 第 {i} 页文字]\n{text}"})
            else:
                png = page.get_pixmap(dpi=200).tobytes("png")
                block = _image_block(png)
                src = block["source"]
                parts.append({"type": "image_url",
                              "image_url": {"url": f"data:{src['media_type']};base64,{src['data']}"}})
    return parts


def _call_deepseek(content: list[dict]) -> str:
    import openai

    client = openai.OpenAI(api_key=os.environ["DEEPSEEK_API_KEY"], base_url=DEEPSEEK_BASE_URL,
                           timeout=300, max_retries=2)
    system = f"{SYSTEM_PROMPT}\n\n{FIELD_GUIDE}\n\n只输出一个 JSON 对象，结构如下（数组可有多行，没有内容时为空数组）：\n{_json_template()}"
    try:
        response = client.chat.completions.create(
            model=DEEPSEEK_MODEL,
            max_tokens=32000,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system},
                      {"role": "user", "content": _to_openai_parts(content)}],
        )
    except openai.AuthenticationError:
        raise RecognitionError("DeepSeek API Key 无效，请检查 DEEPSEEK_API_KEY")
    except openai.PermissionDeniedError:
        raise RecognitionError("DeepSeek API Key 没有调用该模型的权限")
    except openai.RateLimitError:
        raise RecognitionError("调用太频繁或余额不足，请稍后再试或检查 DeepSeek 账户余额")
    except openai.BadRequestError as e:
        raise RecognitionError(f"识别请求被拒绝：{e.message}（如使用的模型不支持图片，请改用 deepseek-flash）")
    except openai.APIStatusError as e:
        if e.status_code == 402:
            raise RecognitionError("DeepSeek 账户余额不足，请充值后再试")
        raise RecognitionError(f"识别服务出错（{e.status_code}），请稍后重试")
    except openai.APIConnectionError:
        raise RecognitionError("无法连接 DeepSeek，请检查服务器网络")

    choice = response.choices[0]
    if choice.finish_reason == "length":
        raise RecognitionError("单据内容过长，识别被截断，请分页上传")
    return choice.message.content or ""
