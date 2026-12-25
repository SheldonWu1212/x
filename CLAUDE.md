# 技术通知平台

铸造企业工艺技术室的单据录入平台：上传通知单 / 专项计划的扫描件、照片、PDF、Word、Excel，
调用大模型识别成结构化数据，对照原件核对后保存，可检索、导出清单、打印。用户为中文使用者，界面、提示、提交说明一律用中文。

## 运行环境

- 用户在自己的 Windows 电脑上部署（后期迁到服务器）。安装：`setup.bat`；打开：桌面图标（`launch.vbs`，后台 pythonw 运行 `serve.py`）；停止：`stop.bat`；更新：`update.bat`（从 GitHub 下载本分支最新代码覆盖并重启）；带窗口排错：`start.bat`。
- 改了 Python 代码后要重启平台才生效：`stop.bat` 后再双击桌面图标。只改 `app/static/` 下的前端文件，浏览器刷新即可。
- 配置在 `.env`（已在 .gitignore，绝不提交）：`DEEPSEEK_API_KEY` / `ANTHROPIC_API_KEY`、`RECOGNIZER`、`PORT`、`DATA_DIR`、`DELETE_PASSWORD`（删除单据的 4 位数字密码，默认 `1234`）。
- 数据在 `data/`（`records.db` + `uploads/` + `server.log`），升级、迁移时保留，不要删除。
- 测试：`python -m pytest tests -q`（不调用真实识别服务）。

## 代码结构

- `app/schema.py`：单据字段定义（识别 JSON Schema 与存储共用）、`normalize()`、专项计划编号自动加前缀 Z（`format_doc_no`）。
- `app/extract.py`：文件预处理（图片摆正压缩、Word/Excel 文本提取、PDF）+ 识别服务。`provider()` 按 `RECOGNIZER` 或已配置的 Key 选择 DeepSeek（OpenAI 兼容接口，默认模型 `deepseek-flash`，支持图片）或 Claude。
- `app/ledger.py`：通知单清单 / 专项计划清单取数规则——生产数量取 `production_qty`（识别时提取 X箱/X包/X件，排除取样检测数量；旧记录回退到变更表数量或计划数量）；试验时间取负责部门含“造型”的步骤时间；需跟踪项取计划内容为清理/检验的步骤，通知单无计划内容列时取清理车间、质保室/质量室负责的步骤。
- 跟踪点检日历：`ledger.tracking_items()` 生成跟踪项（日期取完成时间→开始时间→试验日期），点检记录存 `checks` 表，以 (doc_id, 环节|部门|内容 的哈希) 为键。
- 列表排序：`db.sort_records()`，编号按数字部分自然排序，空编号排最后；参数 `sort=no_desc|no_asc|date_desc|date_asc`。
- 数据库只做“新增表 / 新增字段”式升级（`CREATE TABLE IF NOT EXISTS`、读取时 `normalize()` 补字段），不得删改用户已有数据。
- `app/db.py`：SQLite；`app/main.py`：FastAPI 接口与 Excel 导出；`app/static/`：Vue 3 单页（Vue 已放在 vendor，内网可用）。

## 约定

- Windows 脚本编码：`.bat` 为 UTF-8 + CRLF 且首行后 `chcp 65001`，`if (...)` 块内的 echo 不能出现半角括号；`.ps1` 为 UTF-8 带 BOM；`.vbs` 为 UTF-16 LE 带 BOM。`.gitattributes` 已对这三类文件设为 `-text`。
- 版本号：每次改代码都要同时更新 `app/__init__.py` 的 `VERSION` 和 `app/static/app.js` 的 `APP_VERSION`（页面比对两者，不一致时提示用户重启后台）。
- 新增字段：在 `app/schema.py` 的 `DOCUMENT_SCHEMA` 中加，再在 `app/static/index.html` 表单中加输入框；DeepSeek 的提示词字段说明在 `extract.py` 的 `FIELD_GUIDE`。
- 代码仓库：GitHub `SheldonWu1212/x`，分支 `claude/bold-cannon-w09153`。
