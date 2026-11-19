"""后台启动入口（桌面图标 / 开机自启用）。

读取项目目录下的 .env，日志写入 data/server.log，进程号写入 data/server.pid，
供 launch.vbs 以无窗口方式（pythonw）启动、stop.bat 停止。
"""
import atexit
import os
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
os.chdir(ROOT)
sys.path.insert(0, ROOT)


def load_env(path: str) -> None:
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8-sig") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key and value and key not in os.environ:
                os.environ[key] = value


load_env(os.path.join(ROOT, ".env"))

data_dir = os.environ.get("DATA_DIR") or os.path.join(ROOT, "data")
os.makedirs(data_dir, exist_ok=True)

# pythonw 没有控制台，输出改写到日志文件
if sys.stdout is None or sys.stderr is None or "--log" in sys.argv:
    log = open(os.path.join(data_dir, "server.log"), "a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stderr = log

pid_file = os.path.join(data_dir, "server.pid")
with open(pid_file, "w") as f:
    f.write(str(os.getpid()))


@atexit.register
def _cleanup():
    try:
        os.remove(pid_file)
    except OSError:
        pass


import uvicorn  # noqa: E402

uvicorn.run("app.main:app", host=os.environ.get("HOST", "0.0.0.0"), port=int(os.environ.get("PORT", "8000")))
