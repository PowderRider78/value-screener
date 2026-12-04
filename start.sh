#!/usr/bin/env bash
# Start (or restart) the scheduler + web server in the background, and optionally a Cloudflare quick tunnel.
#   ./start.sh            server + scheduler on :8765
#   ./start.sh --tunnel   also start `cloudflared tunnel --url http://localhost:8765` (URL changes every restart)
cd "$(dirname "$0")"
mkdir -p logs
# Keep the box scheduler on the same scoring version as the live site (repo variable BLINK_SCORING).
export BLINK_SCORING="${BLINK_SCORING:-v2}"
pkill -f "screener schedule" 2>/dev/null; sleep 1
setsid nohup env BLINK_SCORING="$BLINK_SCORING" .venv/bin/python -m screener schedule --port 8765 --interval 15 --start 08:30 --end 17:30 >> logs/server.log 2>&1 < /dev/null &
echo "server PID $!  -> http://127.0.0.1:8765/"
if [[ "$1" == "--tunnel" ]]; then
  pkill -f "cloudflared tunnel" 2>/dev/null; sleep 1
  CF=$(command -v cloudflared || echo "$HOME/.local/bin/cloudflared")
  setsid nohup "$CF" tunnel --no-autoupdate --url http://localhost:8765 > logs/cloudflared.log 2>&1 < /dev/null &
  echo "cloudflared PID $!"; sleep 12
  grep -o "https://[a-z0-9-]*\.trycloudflare\.com" logs/cloudflared.log | head -1
fi
