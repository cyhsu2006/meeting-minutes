#!/bin/bash
cd "$(dirname "$0")"

if [ -f ".venv/bin/activate" ]; then
  source .venv/bin/activate
fi

if [ -f ".env" ]; then
  export $(grep -v '^#' .env | grep -v '^$' | xargs)
fi

PORT="${PORT:-7788}"
LOCAL_IP=$(hostname -I | awk '{print $1}')

echo "=== 會議紀錄產生器 ==="
echo "後端: ${LLM_BACKEND:-ollama}"
echo "網址: http://${LOCAL_IP}:${PORT}"
echo ""

exec uvicorn main:app --host 0.0.0.0 --port "$PORT" --workers 1
