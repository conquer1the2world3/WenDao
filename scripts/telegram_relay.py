import os
import sys
import json
import logging
import urllib.request
import urllib.error
from datetime import datetime
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler

BASE_DIR = Path(__file__).resolve().parent.parent
ENV_FILE = BASE_DIR / ".env"

env_vars = {}
with open(ENV_FILE, encoding="utf-8") as f:
    for line in f:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        env_vars[key.strip()] = value.strip().strip("\"'")

BOT_TOKEN = env_vars.get("TELEGRAM_BOT_TOKEN")
CHAT_ID = env_vars.get("TELEGRAM_CHAT_ID")
TELEGRAM_API = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
        logging.FileHandler(str(LOG_DIR / "relay.log"), encoding="utf-8"),
    ],
)
logger = logging.getLogger("telegram_relay")


def format_message(data: dict) -> str:
    msg = data.get("message", "")
    ai_summary = data.get("ai_summary", "")
    news_count = data.get("news_count")
    lines = [f"\U0001f4ec {msg}"]
    if ai_summary:
        lines.append(f"\U0001f916 {ai_summary}")
    if news_count is not None:
        lines.append(f"\U0001f4ca \u5171 {news_count} \u6761")
    return "\n\n".join(lines)


class RelayHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path == "/health":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps({"status": "running", "since": start_time}).encode())
        else:
            self.send_response(404)
            self.end_headers()

    def do_POST(self):
        content_length = int(self.headers.get("Content-Length", 0))
        body = self.rfile.read(content_length)
        try:
            data = json.loads(body)
        except Exception:
            data = {}
        logger.info(f"[RECEIVED] {json.dumps(data, ensure_ascii=False)}")
        body_data = data.get("data", data)
        text = format_message(body_data)
        payload = json.dumps({
            "chat_id": CHAT_ID,
            "text": text,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        }).encode()
        req = urllib.request.Request(TELEGRAM_API, data=payload, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                result = json.loads(resp.read())
                if result.get("ok"):
                    msg_id = result["result"]["message_id"]
                    logger.info(f"[SENT] msg_id={msg_id}: {json.dumps(body_data, ensure_ascii=False)}")
                else:
                    logger.error(f"[FAIL] Telegram API error: {result}")
        except Exception as e:
            logger.error(f"[FAIL] Request failed: {e}")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(json.dumps({"ok": True}).encode())

    def log_message(self, fmt, *args):
        pass


start_time = datetime.now().isoformat()

if __name__ == "__main__":
    if not BOT_TOKEN or not CHAT_ID:
        logger.error("TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set in .env")
        sys.exit(1)
    port = 19999
    server = HTTPServer(("0.0.0.0", port), RelayHandler)
    logger.info(f"Telegram relay listening on 0.0.0.0:{port}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        server.server_close()
