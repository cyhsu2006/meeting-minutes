#!/bin/bash
set -e

echo "=============================="
echo "  會議紀錄產生器 - 安裝程式"
echo "=============================="
echo ""

# 檢查 Python
if ! command -v python3 &>/dev/null; then
  echo "❌ 找不到 python3，請先安裝 Python 3.10+"
  exit 1
fi

PY_VER=$(python3 -c "import sys; print(f'{sys.version_info.major}.{sys.version_info.minor}')")
echo "✅ Python $PY_VER"

# 檢查 ffmpeg
if ! command -v ffmpeg &>/dev/null; then
  echo "⚠️  找不到 ffmpeg，嘗試自動安裝…"
  sudo apt-get install -y ffmpeg
fi
echo "✅ ffmpeg $(ffmpeg -version 2>&1 | head -1 | awk '{print $3}')"

# 建立虛擬環境
if [ ! -d ".venv" ]; then
  echo ""
  echo "建立虛擬環境 .venv …"
  python3 -m venv .venv
fi
source .venv/bin/activate
echo "✅ 虛擬環境已啟用"

# 安裝套件
echo ""
echo "安裝 Python 套件（首次約需 3-5 分鐘，含下載 Whisper 模型）…"
pip install --upgrade pip -q
pip install -r requirements.txt -q
echo "✅ 套件安裝完成"

# 設定 .env
if [ ! -f ".env" ]; then
  echo ""
  echo "設定環境變數 (.env)…"
  cp .env.example .env

  echo ""
  read -rp "請輸入存取密碼（留空使用預設 changeme）: " pwd_input
  if [ -n "$pwd_input" ]; then
    sed -i "s/^APP_PASSWORD=.*/APP_PASSWORD=$pwd_input/" .env
  fi

  echo ""
  echo "選擇 LLM 後端："
  echo "  1) Ollama（本機，需先跑 ollama serve）"
  echo "  2) Claude API（需要 Anthropic API key）"
  read -rp "請輸入 1 或 2 [預設 1]: " backend_choice
  if [ "$backend_choice" = "2" ]; then
    sed -i "s/^LLM_BACKEND=.*/LLM_BACKEND=claude/" .env
    read -rp "請貼上 ANTHROPIC_API_KEY: " api_key
    if [ -n "$api_key" ]; then
      sed -i "s|^# ANTHROPIC_API_KEY=.*|ANTHROPIC_API_KEY=$api_key|" .env
    fi
  else
    echo ""
    read -rp "Ollama 模型名稱 [預設 qwen3.5:7b]: " model_input
    if [ -n "$model_input" ]; then
      sed -i "s/^OLLAMA_MODEL=.*/OLLAMA_MODEL=$model_input/" .env
    fi
  fi

  echo "✅ .env 已建立"
fi

# 啟動
echo ""
echo "=============================="
echo "  安裝完成！"
echo "=============================="
echo ""
echo "啟動指令："
echo "  source .venv/bin/activate"
echo "  uvicorn main:app --host 0.0.0.0 --port 7788"
echo ""
echo "或直接執行："
echo "  ./start.sh"
echo ""

read -rp "現在立即啟動嗎？[y/N]: " start_now
if [ "$start_now" = "y" ] || [ "$start_now" = "Y" ]; then
  LOCAL_IP=$(hostname -I | awk '{print $1}')
  echo ""
  echo "服務啟動中…網址: http://${LOCAL_IP}:7788"
  uvicorn main:app --host 0.0.0.0 --port 7788
fi
