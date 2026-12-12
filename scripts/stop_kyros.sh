#!/data/data/ai.antigem/files/usr/bin/bash
set -euo pipefail

HOME_DIR="/data/user/0/ai.antigem/files/home"
LOG_DIR="$HOME_DIR/logs"

stop_by_pidfile() {
  local name="$1"
  local pidfile="$LOG_DIR/$name.pid"
  if [ -f "$pidfile" ]; then
    local pid
    pid=$(cat "$pidfile" 2>/dev/null || true)
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      echo "[kyros] Stopping $name (PID $pid)..."
      kill "$pid" 2>/dev/null || true
      sleep 0.5
      if kill -0 "$pid" 2>/dev/null; then
        kill -9 "$pid" 2>/dev/null || true
      fi
    fi
    rm -f "$pidfile"
  fi
}

stop_by_pidfile "kyros-server"
stop_by_pidfile "needle-router"
stop_by_pidfile "llama-server"

# Clean up any child python/llama processes if launched without pidfile or inside proot
pkill -f "backend\.server" 2>/dev/null || true
pkill -f "needle_router\.py" 2>/dev/null || true
pkill -f "llama-server.*LFM2\.5-230M" 2>/dev/null || true

echo "[kyros] All KYROS services stopped."
