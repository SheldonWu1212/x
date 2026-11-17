#!/usr/bin/env bash
# 启动录入平台：./run.sh   （默认端口 8000，可用 PORT=8080 ./run.sh 修改）
set -e
cd "$(dirname "$0")"
if [ -f .env ]; then set -a; . ./.env; set +a; fi
exec python3 -m uvicorn app.main:app --host 0.0.0.0 --port "${PORT:-8000}"
