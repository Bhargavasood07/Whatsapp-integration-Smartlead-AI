"""Sends a properly HMAC-SHA256 signed YCloud webhook to the local FastAPI server."""

import argparse
import hashlib
import hmac
import json
import sys
import time
import uuid
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

import httpx  # noqa: E402

from app.config import settings  # noqa: E402


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://localhost:8000/webhooks/ycloud")
    parser.add_argument("--from-phone", default="+919800000999")
    parser.add_argument("--name", default="Live Webhook Test")
    parser.add_argument(
        "--text",
        default="Hi! What is the price for 30 custom hampers? I want to order by 25 Jan.",
    )
    args = parser.parse_args()

    event_id = f"evt_test_{uuid.uuid4().hex[:10]}"
    payload = {
        "id": event_id,
        "type": "whatsapp.inbound_message.received",
        "whatsappInboundMessage": {
            "id": f"wamid.test.{uuid.uuid4().hex[:8]}",
            "from": args.from_phone,
            "customerProfile": {"name": args.name},
            "type": "text",
            "text": {"body": args.text},
            "sendTime": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        },
    }
    raw = json.dumps(payload).encode("utf-8")
    ts = str(int(time.time()))
    sig = hmac.new(
        settings.ycloud_webhook_secret.encode("utf-8"),
        ts.encode("utf-8") + b"." + raw,
        hashlib.sha256,
    ).hexdigest()

    resp = httpx.post(
        args.url,
        content=raw,
        headers={
            "Content-Type": "application/json",
            "YCloud-Signature": f"t={ts},s={sig}",
        },
        timeout=10.0,
    )
    print(f"Webhook {event_id} -> HTTP {resp.status_code}: {resp.text}")


if __name__ == "__main__":
    main()
