#!/data/data/ai.antigem/files/usr/bin/bash
set -euo pipefail

HOME_DIR="/data/user/0/ai.antigem/files/home"
LOG_DIR="$HOME_DIR/logs"
KYROS_DIR="$HOME_DIR/kyros-v1"
MODEL_PATH="$HOME_DIR/models/LFM2.5-230M-Q4_K_M.gguf"

mkdir -p "$LOG_DIR"

is_port_up() {
  local port="$1"
  python3 - "$port" <<'PY' 2>/dev/null
import socket, sys
s = socket.socket()
s.settimeout(0.3)
try:
    s.connect(("127.0.0.1", int(sys.argv[1])))
    sys.exit(0)
except OSError:
    sys.exit(1)
finally:
    s.close()
PY
}

# 1. Start LFM2.5-230M llama-server on 127.0.0.1:8080
if is_port_up 8080; then
  echo "[kyros] llama-server already listening on 127.0.0.1:8080"
elif [ -f "$MODEL_PATH" ] && command -v llama-server >/dev/null 2>&1; then
  echo "[kyros] Starting llama-server (LFM2.5-230M) on 127.0.0.1:8080..."
  nohup llama-server -m "$MODEL_PATH" --host 127.0.0.1 --port 8080 -c 2048 -t 4 \
    > "$LOG_DIR/llama-server.log" 2>&1 &
  echo $! > "$LOG_DIR/llama-server.pid"
else
  echo "[kyros] Warning: llama-server or $MODEL_PATH not found; skipping :8080"
fi

# 2. Start Needle 3 device-action microservice on 127.0.0.1:8085 inside Ubuntu proot-distro
if is_port_up 8085; then
  echo "[kyros] Needle router already listening on 127.0.0.1:8085"
else
  echo "[kyros] Starting Needle router on 127.0.0.1:8085..."
  nohup proot-distro login ubuntu -- bash -c \
    "unset ANDROID_ROOT ANDROID_DATA; export NEEDLE_TELEMETRY=0 DO_NOT_TRACK=1 HF_HUB_OFFLINE=1 NEEDLE_GENERATION=2 PATH=/data/data/ai.antigem/files/usr/bin:/data/user/0/ai.antigem/files/usr/bin:\$PATH; exec /root/needle-venv/bin/python /data/data/ai.antigem/files/home/kyros-v1/backend/needle_router.py --host 127.0.0.1 --port 8085" \
    > "$LOG_DIR/needle-router.log" 2>&1 &
  echo $! > "$LOG_DIR/needle-router.pid"

  for _ in $(seq 1 30); do
    if is_port_up 8085; then
      break
    fi
    sleep 0.5
  done
fi

# 3. Start KYROS V1 backend on 127.0.0.1:8765
if is_port_up 8765; then
  echo "[kyros] KYROS server already listening on 127.0.0.1:8765"
else
  echo "[kyros] Starting KYROS V1 backend on 127.0.0.1:8765..."
  cd "$KYROS_DIR"
  nohup python3 -m backend.server --port 8765 \
    > "$LOG_DIR/kyros-server.log" 2>&1 &
  echo $! > "$LOG_DIR/kyros-server.pid"

  for _ in $(seq 1 20); do
    if is_port_up 8765; then
      break
    fi
    sleep 0.5
  done
fi

echo "[kyros] Services ready:"
echo "  - KYROS UI/API: http://127.0.0.1:8765"
echo "  - Needle Router: http://127.0.0.1:8085/health"
echo "  - LFM2.5-230M:   http://127.0.0.1:8080/v1"
grep -m 1 "Browser Unlock Pairing Code:" "$LOG_DIR/kyros-server.log" 2>/dev/null || true
