import hashlib
import hmac
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Optional

import httpx
import jwt
from dotenv import load_dotenv
from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import (
    DateTime,
    ForeignKey,
    Integer,
    String,
    Text,
    create_engine,
    func,
    inspect,
    or_,
    select,
    text,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

load_dotenv()

DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./smartlead.db")
VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
APP_SECRET = os.getenv("WHATSAPP_APP_SECRET", "")
BUSINESS_NUMBER = os.getenv("WHATSAPP_BUSINESS_NUMBER", "") or os.getenv("WA_BUSINESS_NUMBER", "")
PHONE_NUMBER_ID = os.getenv("WHATSAPP_PHONE_NUMBER_ID", "")
EMBEDDED_SIGNUP_PROVIDER = os.getenv("EMBEDDED_SIGNUP_PROVIDER", "meta_tech_provider")
EMBEDDED_SIGNUP_CONFIG_ID = os.getenv("EMBEDDED_SIGNUP_CONFIG_ID", "")

DASHBOARD_USERNAME = os.getenv("DASHBOARD_USERNAME", "owner@omission.in")
DASHBOARD_PASSWORD = os.getenv("DASHBOARD_PASSWORD", "omission2026")
DASHBOARD_PASSWORD_HASH = os.getenv("DASHBOARD_PASSWORD_HASH", "")
JWT_SECRET = os.getenv("JWT_SECRET", "dev-insecure-jwt-secret-change-me")
JWT_EXPIRE_HOURS = int(os.getenv("JWT_EXPIRE_HOURS", "24"))
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY", "")
GEMINI_MODEL = os.getenv("GEMINI_MODEL", "gemini-3.1-flash-lite")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

ROOT_DIR = Path(__file__).resolve().parents[1]
FRONTEND_DIR = ROOT_DIR / "frontend"


class Base(DeclarativeBase):
    pass


class Lead(Base):
    __tablename__ = "leads"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    phone: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    name: Mapped[Optional[str]] = mapped_column(String(160), nullable=True)
    source: Mapped[str] = mapped_column(String(40), default="whatsapp")
    category: Mapped[str] = mapped_column(String(16), default="Cold")
    intent: Mapped[str] = mapped_column(String(80), default="unknown")
    sentiment: Mapped[str] = mapped_column(String(24), default="neutral")
    keywords: Mapped[str] = mapped_column(Text, default="[]")
    ai_summary: Mapped[str] = mapped_column(Text, default="")
    urgency: Mapped[Optional[str]] = mapped_column(String(16), nullable=True)
    insight_summary: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    product_interest: Mapped[Optional[str]] = mapped_column(String(240), nullable=True)
    stage: Mapped[str] = mapped_column(String(32), default="New")
    assigned_to: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    follow_up_status: Mapped[str] = mapped_column(String(24), default="pending")
    next_follow_up: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    messages: Mapped[list["Message"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan", order_by="Message.id.asc()"
    )
    remarks: Mapped[list["Remark"]] = relationship(
        back_populates="lead", cascade="all, delete-orphan", order_by="Remark.created_at.desc()"
    )


class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    whatsapp_message_id: Mapped[Optional[str]] = mapped_column(
        String(160), unique=True, nullable=True, index=True
    )
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    direction: Mapped[str] = mapped_column(String(12), default="inbound")
    source: Mapped[str] = mapped_column(String(32), default="cloud_inbound")
    message_type: Mapped[str] = mapped_column(String(32), default="text")
    body: Mapped[str] = mapped_column(Text, default="")
    wa_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    lead: Mapped[Lead] = relationship(back_populates="messages")


class WebhookEvent(Base):
    __tablename__ = "webhook_events"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_key: Mapped[str] = mapped_column(String(128), unique=True, index=True)
    field: Mapped[str] = mapped_column(String(64), default="messages")
    events_count: Mapped[int] = mapped_column(Integer, default=1)
    summary: Mapped[str] = mapped_column(Text, default="")
    received_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )


class Remark(Base):
    __tablename__ = "remarks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(120), default="team")
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(timezone.utc)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(timezone.utc),
        onupdate=lambda: datetime.now(timezone.utc),
    )
    lead: Mapped[Lead] = relationship(back_populates="remarks")


# --- Schemas ---
class LoginRequest(BaseModel):
    username: str = Field(min_length=1, max_length=160)
    password: str = Field(min_length=1, max_length=256)


class RemarkIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    author: str = Field(default="owner", max_length=120)


class RemarkUpdate(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    author: Optional[str] = Field(default=None, max_length=120)


class LeadUpdate(BaseModel):
    name: Optional[str] = None
    category: Optional[str] = None
    stage: Optional[str] = None
    assigned_to: Optional[str] = None
    follow_up_status: Optional[str] = None
    product_interest: Optional[str] = None
    next_follow_up: Optional[datetime] = None


class DemoMessageIn(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    name: Optional[str] = None
    direction: str = Field(default="inbound", pattern="^(inbound|outbound)$")
    text: str = Field(min_length=1, max_length=4000)


class ChatExportImportIn(BaseModel):
    phone: str = Field(min_length=6, max_length=32)
    owner_name: str = "O-Mission Crafting"
    export_text: str = Field(min_length=1)


class CoexistenceSimIn(BaseModel):
    scenario: Literal["inbound", "smb_echo", "history_and_contacts", "full_demo"] = "full_demo"
    phone: str = Field(default="+919855501234", min_length=6, max_length=32)
    name: Optional[str] = Field(default="Neha Kapoor", max_length=160)
    text: Optional[str] = Field(default=None, max_length=2000)


class PrivacyConfigIn(BaseModel):
    single_user_lock_enabled: bool = False
    target_lead_phone: str = Field(default="", max_length=32)
    target_lead_name: str = Field(default="", max_length=120)
    manual_chat_only: bool = True


# --- Schema Migration Helper (keeps pre-existing smartlead.db files compatible) ---
def _ensure_schema() -> None:
    Base.metadata.create_all(bind=engine)
    insp = inspect(engine)
    lead_cols = {c["name"] for c in insp.get_columns("leads")}
    remark_cols = {c["name"] for c in insp.get_columns("remarks")}
    msg_cols = {c["name"] for c in insp.get_columns("messages")}

    alter_stmts: list[str] = []
    if "keywords" not in lead_cols:
        alter_stmts.append("ALTER TABLE leads ADD COLUMN keywords TEXT DEFAULT '[]'")
    if "ai_summary" not in lead_cols:
        alter_stmts.append("ALTER TABLE leads ADD COLUMN ai_summary TEXT DEFAULT ''")
    if "urgency" not in lead_cols:
        alter_stmts.append("ALTER TABLE leads ADD COLUMN urgency VARCHAR(16)")
    if "insight_summary" not in lead_cols:
        alter_stmts.append("ALTER TABLE leads ADD COLUMN insight_summary TEXT")
    if "product_interest" not in lead_cols:
        alter_stmts.append("ALTER TABLE leads ADD COLUMN product_interest VARCHAR(240)")
    if "follow_up_status" not in lead_cols:
        alter_stmts.append("ALTER TABLE leads ADD COLUMN follow_up_status VARCHAR(24) DEFAULT 'pending'")
    if "updated_at" not in remark_cols:
        alter_stmts.append("ALTER TABLE remarks ADD COLUMN updated_at DATETIME")
    if "source" not in msg_cols:
        alter_stmts.append("ALTER TABLE messages ADD COLUMN source VARCHAR(32) DEFAULT 'cloud_inbound'")

    if alter_stmts:
        with engine.begin() as conn:
            for stmt in alter_stmts:
                conn.execute(text(stmt))


_ensure_schema()


# --- Auth Helpers ---
security = HTTPBearer(auto_error=False)


def hash_password(password: str, salt: Optional[str] = None) -> str:
    salt_hex = salt or os.urandom(16).hex()
    digest = hashlib.pbkdf2_hmac(
        "sha256", password.encode("utf-8"), salt_hex.encode("utf-8"), 120_000
    ).hex()
    return f"pbkdf2_sha256${salt_hex}${digest}"


def verify_credentials(username: str, password: str) -> bool:
    expected_user = os.getenv("DASHBOARD_USERNAME", DASHBOARD_USERNAME).strip().lower()
    if not hmac.compare_digest(username.strip().lower(), expected_user):
        return False
    pw_hash = os.getenv("DASHBOARD_PASSWORD_HASH", DASHBOARD_PASSWORD_HASH)
    if pw_hash:
        parts = pw_hash.split("$")
        if len(parts) != 3 or parts[0] != "pbkdf2_sha256":
            return False
        return hmac.compare_digest(hash_password(password, salt=parts[1]), pw_hash)
    expected_pw = os.getenv("DASHBOARD_PASSWORD", DASHBOARD_PASSWORD)
    return hmac.compare_digest(password, expected_pw)


def create_token(username: str) -> tuple[str, datetime]:
    expires = datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_HOURS)
    secret = os.getenv("JWT_SECRET", JWT_SECRET)
    token = jwt.encode(
        {"sub": username, "role": "owner", "exp": expires},
        secret,
        algorithm="HS256",
    )
    return token, expires


def require_auth(credentials: Optional[HTTPAuthorizationCredentials] = Depends(security)) -> dict:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
        )
    secret = os.getenv("JWT_SECRET", JWT_SECRET)
    try:
        return jwt.decode(credentials.credentials, secret, algorithms=["HS256"])
    except jwt.PyJWTError:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired token",
        )


# --- Text Analysis Engine (Baseline + Optional Gemini Upgrade) ---
HOT_TERMS = (
    "price",
    "pricing",
    "buy",
    "purchase",
    "order",
    "quotation",
    "quote",
    "urgent",
    "book",
    "pay",
    "upi",
    "confirm",
    "bulk",
)
WARM_TERMS = (
    "details",
    "information",
    "catalog",
    "available",
    "cost",
    "options",
    "demo",
    "custom",
    "customize",
    "customise",
    "delivery",
    "shipping",
)
COMPLAINT_TERMS = ("not interested", "cancel", "bad", "problem", "damaged", "refund", "broken", "complaint")


def analyse_text_baseline(body: str) -> tuple[str, str, str, list[str], str, Optional[str]]:
    value = (body or "").lower()
    hot_hits = [t for t in HOT_TERMS if t in value]
    warm_hits = [t for t in WARM_TERMS if t in value]
    comp_hits = [t for t in COMPLAINT_TERMS if t in value]

    if comp_hits:
        intent = "complaint_or_support"
        sentiment = "negative"
        category = "Hot"
        summary = f"Urgent attention needed ({', '.join(comp_hits[:2])})."
    elif hot_hits:
        intent = "purchase_or_quote"
        sentiment = "positive" if any(w in value for w in ("interested", "thanks", "great", "yes", "like", "please")) else "neutral"
        category = "Hot"
        summary = f"High-intent buyer asking about {', '.join(hot_hits[:3])}."
    elif warm_hits:
        intent = "product_information"
        sentiment = "positive" if any(w in value for w in ("interested", "thanks", "great", "yes", "like")) else "neutral"
        category = "Warm"
        summary = f"Exploring options ({', '.join(warm_hits[:3])})."
    else:
        intent = "general_enquiry"
        sentiment = "positive" if any(w in value for w in ("hi", "hello", "thanks", "great")) else "neutral"
        category = "Cold"
        summary = "General enquiry or initial greeting."

    keywords = list(dict.fromkeys(comp_hits + hot_hits + warm_hits))[:6]
    if not keywords:
        keywords = [w for w in re.findall(r"[a-z]{4,}", value) if w not in ("what", "with", "this", "that", "your", "have")][:4]

    qty_match = re.search(r"\b(\d+)\s*(?:boxes|hampers|units|pcs|pieces|sets)?\b", value)
    product_hint = None
    for prod in ("gift box", "gift boxes", "wedding box", "hamper", "hampers", "candles", "corporate", "custom"):
        if prod in value:
            product_hint = (f"{qty_match.group(1)} " if qty_match else "") + prod.title()
            break

    return category, intent, sentiment, keywords, summary, product_hint


async def analyse_text_with_optional_gemini(body: str) -> tuple[str, str, str, list[str], str, Optional[str]]:
    api_key = os.getenv("GEMINI_API_KEY", GEMINI_API_KEY)
    if not api_key:
        return analyse_text_baseline(body)
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{GEMINI_MODEL}:generateContent"
        prompt = (
            "Analyze this WhatsApp customer message for O-Mission Crafting and return ONLY JSON with keys: "
            "category ('Hot'|'Warm'|'Cold'), intent (string), sentiment ('positive'|'neutral'|'negative'), "
            "keywords (list of up to 5 short strings), summary (1 short sentence), product_interest (string or null). "
            f"Message: {body}"
        )
        async with httpx.AsyncClient(timeout=12.0) as client:
            resp = await client.post(
                url,
                headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
                json={
                    "contents": [{"parts": [{"text": prompt}]}],
                    "generationConfig": {"temperature": 0.1, "responseMimeType": "application/json"},
                },
            )
            resp.raise_for_status()
            data = resp.json()
            raw_txt = data["candidates"][0]["content"]["parts"][0]["text"]
            parsed = json.loads(raw_txt.replace("```json", "").replace("```", "").strip())
            cat = parsed.get("category") if parsed.get("category") in ("Hot", "Warm", "Cold") else "Warm"
            sent = parsed.get("sentiment") if parsed.get("sentiment") in ("positive", "neutral", "negative") else "neutral"
            return (
                cat,
                str(parsed.get("intent") or "general_enquiry"),
                sent,
                [str(k) for k in (parsed.get("keywords") or [])[:6]],
                str(parsed.get("summary") or ""),
                parsed.get("product_interest"),
            )
    except Exception:
        return analyse_text_baseline(body)


def analyse_text(text_body: str):
    """Backwards-compatible synchronous helper returning (category, intent, sentiment)."""
    cat, intent, sent, _, _, _ = analyse_text_baseline(text_body)
    return cat, intent, sent


def _phone_digits(raw: Optional[str]) -> str:
    return re.sub(r"\D", "", str(raw or ""))


def _canonical_phone(raw: Optional[str]) -> str:
    text_val = str(raw or "").strip()
    digits = _phone_digits(text_val)
    if len(digits) >= 7:
        return f"+{digits}"
    return text_val


def _configured_business_digits(extra_phones: list[str] | None = None) -> set[str]:
    candidates = [
        os.getenv("WHATSAPP_BUSINESS_NUMBER", BUSINESS_NUMBER),
        os.getenv("WA_BUSINESS_NUMBER", ""),
        *(extra_phones or []),
    ]
    return {d for d in (_phone_digits(c) for c in candidates) if d}


def _msg_sort_key(msg: Message) -> tuple[datetime, int]:
    ts = msg.wa_timestamp or msg.created_at or datetime.min.replace(tzinfo=timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts, msg.id


def get_or_create_lead(
    db,
    phone: str,
    name: Optional[str] = None,
    source: str = "whatsapp",
    update_name: bool = False,
) -> Lead:
    clean_raw = str(phone or "").strip()
    digits = _phone_digits(clean_raw)
    canon = _canonical_phone(clean_raw)
    lookup_vals = list(dict.fromkeys([v for v in (canon, digits, clean_raw) if v]))
    lead = db.scalar(select(Lead).where(Lead.phone.in_(lookup_vals)))
    if lead is None:
        lead = Lead(phone=canon, name=name, source=source)
        db.add(lead)
        db.flush()
    else:
        if name and (update_name or not lead.name):
            lead.name = name
        if lead.phone != canon and not db.scalar(select(Lead.id).where(Lead.phone == canon)):
            lead.phone = canon
    return lead


def _parse_keywords(raw: Optional[str]) -> list[str]:
    if not raw:
        return []
    try:
        data = json.loads(raw)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _serialize_lead(x: Lead, include_details: bool = False) -> dict:
    ordered_msgs = sorted(x.messages, key=_msg_sort_key)
    echo_msgs = [m for m in ordered_msgs if m.direction == "outbound" and m.source in ("smb_echo", "manual")]
    last_manual_reply = echo_msgs[-1].body if echo_msgs else None
    payload = {
        "id": x.id,
        "name": x.name,
        "phone": x.phone,
        "source": x.source,
        "category": x.category,
        "intent": x.intent,
        "sentiment": x.sentiment,
        "urgency": x.urgency or ("high" if x.category == "Hot" else ("medium" if x.category == "Warm" else "low")),
        "insight_summary": x.insight_summary or x.ai_summary or "",
        "last_manual_reply": last_manual_reply,
        "keywords": _parse_keywords(x.keywords),
        "ai_summary": x.ai_summary or "",
        "product_interest": x.product_interest,
        "stage": x.stage,
        "assigned_to": x.assigned_to,
        "follow_up_status": x.follow_up_status or "pending",
        "next_follow_up": x.next_follow_up,
        "message_count": len(ordered_msgs),
        "remark_count": len(x.remarks),
        "last_message": ordered_msgs[-1].body if ordered_msgs else "",
        "updated_at": x.updated_at,
        "created_at": x.created_at,
    }
    if include_details:
        payload["messages"] = [
            {
                "id": m.id,
                "direction": m.direction,
                "source": m.source or "cloud_inbound",
                "type": m.message_type,
                "body": m.body,
                "timestamp": m.wa_timestamp or m.created_at,
            }
            for m in ordered_msgs
        ]
        payload["remarks"] = [
            {
                "id": r.id,
                "text": r.text,
                "author": r.author,
                "created_at": r.created_at,
                "updated_at": r.updated_at or r.created_at,
            }
            for r in x.remarks
        ]
    return payload


# --- FastAPI App ---
app = FastAPI(
    title="WA SmartLead AI",
    version="0.2.0",
    description="WhatsApp Cloud API message capture, AI insights & SmartLead dashboard for O-Mission Crafting",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

if FRONTEND_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_dashboard():
    index_path = FRONTEND_DIR / "index.html"
    if not index_path.exists():
        return {"message": "WA SmartLead AI API running. Open /docs for OpenAPI."}
    return FileResponse(str(index_path))


@app.get("/health")
def health():
    db_ok = False
    try:
        with SessionLocal() as db:
            db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    biz_num = os.getenv("WHATSAPP_BUSINESS_NUMBER", BUSINESS_NUMBER) or os.getenv("WA_BUSINESS_NUMBER", "")
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", PHONE_NUMBER_ID)
    return {
        "status": "ok" if db_ok else "degraded",
        "service": "wa-smartlead-ai",
        "database": "ok" if db_ok else "error",
        "auto_replies": False,
        "coexistence_supported": True,
        "verify_token_configured": bool(os.getenv("WHATSAPP_VERIFY_TOKEN", VERIFY_TOKEN)),
        "app_secret_configured": bool(os.getenv("WHATSAPP_APP_SECRET", APP_SECRET)),
        "ycloud_webhook_configured": bool(os.getenv("YCLOUD_WEBHOOK_SECRET", "")),
        "single_user_lock_enabled": _single_user_lock_active(),
        "target_lead_phone": os.getenv("TARGET_LEAD_PHONE", ""),
        "target_lead_name": os.getenv("TARGET_LEAD_NAME", ""),
        "manual_chat_only": os.getenv("MANUAL_CHAT_ONLY", "true").lower() in ("1", "true", "yes", "on"),
        "business_number_configured": bool(biz_num),
        "business_number": biz_num,
        "phone_number_id_configured": bool(phone_id),
        "embedded_signup_provider": os.getenv("EMBEDDED_SIGNUP_PROVIDER", EMBEDDED_SIGNUP_PROVIDER),
        "gemini_configured": bool(os.getenv("GEMINI_API_KEY", GEMINI_API_KEY)),
    }


@app.post("/api/auth/login")
def login(data: LoginRequest):
    if not verify_credentials(data.username, data.password):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid username or password",
        )
    token, expires_at = create_token(data.username)
    return {
        "access_token": token,
        "token_type": "bearer",
        "username": data.username,
        "expires_at": expires_at,
    }


@app.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def verify_webhook(
    mode: Optional[str] = Query(default=None, alias="hub.mode"),
    token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    verify_tok = os.getenv("WHATSAPP_VERIFY_TOKEN", VERIFY_TOKEN)
    if mode == "subscribe" and verify_tok and hmac.compare_digest(token or "", verify_tok):
        return challenge or ""
    raise HTTPException(status_code=403, detail="Webhook verification failed")


def _extract_meta_body(item: dict[str, Any]) -> tuple[str, str]:
    msg_type = str(item.get("type") or "text")
    if msg_type == "text":
        text_obj = item.get("text")
        if isinstance(text_obj, dict):
            return str(text_obj.get("body", "")), msg_type
        return str(text_obj or ""), msg_type
    if msg_type == "button":
        btn = item.get("button") or {}
        return str(btn.get("text") or btn.get("payload") or "[Button reply]"), msg_type
    if msg_type == "interactive":
        inter = item.get("interactive") or {}
        reply = inter.get("button_reply") or inter.get("list_reply") or {}
        return str(reply.get("title") or "[Interactive reply]"), msg_type
    if msg_type in ("image", "document", "audio", "video"):
        media = item.get(msg_type) or {}
        caption = str(media.get("caption") or "").strip()
        label = msg_type.title()
        return f"[{label}] {caption}".strip(), msg_type
    return f"[{msg_type} message]", msg_type


def _parse_wa_timestamp(raw_ts: Any) -> Optional[datetime]:
    if raw_ts is None or raw_ts == "":
        return None
    try:
        if isinstance(raw_ts, (int, float)) or str(raw_ts).isdigit():
            val = float(raw_ts)
            if val > 1e12:
                val /= 1000.0
            return datetime.fromtimestamp(val, timezone.utc)
        if isinstance(raw_ts, str):
            dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (ValueError, TypeError, OSError):
        return None
    return None


def _resolve_direction_and_customer(
    item: dict[str, Any],
    business_digits: set[str],
    force_direction: Optional[str] = None,
    thread_customer: Optional[str] = None,
) -> Optional[tuple[str, str]]:
    from_num = str(item.get("from") or "")
    to_num = str(item.get("to") or item.get("recipient_id") or "")
    if "@g.us" in from_num or "@g.us" in to_num or "@g.us" in str(thread_customer or ""):
        return None

    from_digits = _phone_digits(from_num)
    hc = item.get("history_context") or {}
    from_me_flag = item.get("from_me") is True or hc.get("from_me") is True
    explicit_dir = str(item.get("direction") or "").lower()

    is_outbound = (
        force_direction == "outbound"
        or from_me_flag
        or explicit_dir == "outbound"
        or bool(from_digits and from_digits in business_digits)
    )
    customer_raw = (to_num or thread_customer) if is_outbound else (from_num or thread_customer)
    customer_digits = _phone_digits(customer_raw)
    if not customer_digits or customer_digits in business_digits:
        return None
    return ("outbound" if is_outbound else "inbound"), _canonical_phone(customer_raw)


async def _ingest_meta_payload(payload: dict[str, Any], source_hint: str = "meta_webhook") -> dict[str, Any]:
    """Process Cloud API inbound, SMB message echoes, optional history, and contact state sync."""
    event_key = str(payload.get("id") or "")
    if not event_key:
        digest = hashlib.sha256(json.dumps(payload, sort_keys=True).encode("utf-8")).hexdigest()[:32]
        event_key = f"{source_hint}_{digest}"

    inbound_saved = 0
    echoes_saved = 0
    history_saved = 0
    contacts_synced = 0
    duplicates_skipped = 0
    fields_seen: list[str] = []

    with SessionLocal() as db:
        if db.scalar(select(WebhookEvent.id).where(WebhookEvent.event_key == event_key)):
            return {
                "status": "received",
                "messages_saved": 0,
                "inbound_saved": 0,
                "echoes_saved": 0,
                "history_saved": 0,
                "contacts_synced": 0,
                "duplicates_skipped": 1,
                "duplicate_event": True,
                "auto_replies": False,
            }

        seen_msg_ids: set[str] = set()
        leads_to_analyze: dict[int, tuple[Lead, str, datetime]] = {}

        def _store_item(
            item: dict[str, Any],
            *,
            business_digits: set[str],
            contacts_map: dict[str, str],
            force_direction: Optional[str],
            msg_source: str,
            lead_source: str,
            thread_customer: Optional[str] = None,
        ) -> bool:
            nonlocal duplicates_skipped
            resolved = _resolve_direction_and_customer(
                item,
                business_digits,
                force_direction=force_direction,
                thread_customer=thread_customer,
            )
            if not resolved:
                return False
            direction, customer_phone = resolved
            cust_name = contacts_map.get(_phone_digits(customer_phone)) or (
                (item.get("customerProfile") or {}).get("name")
            )
            if _single_user_lock_active() and not _matches_target_lead(customer_phone, cust_name):
                return False
            message_id = item.get("id") or item.get("wamid")
            if message_id:
                mid = str(message_id)
                if mid in seen_msg_ids or db.scalar(
                    select(Message.id).where(Message.whatsapp_message_id == mid)
                ):
                    duplicates_skipped += 1
                    return False
                seen_msg_ids.add(mid)
            else:
                mid = None

            msg_type = str(item.get("type") or "text")
            body, msg_type = _extract_meta_body(item)
            wa_time = _parse_wa_timestamp(item.get("timestamp"))
            cust_name = contacts_map.get(_phone_digits(customer_phone))
            lead = get_or_create_lead(db, customer_phone, cust_name, source=lead_source)
            lead.updated_at = datetime.now(timezone.utc)

            db.add(
                Message(
                    whatsapp_message_id=mid,
                    lead=lead,
                    direction=direction,
                    source=msg_source,
                    message_type=msg_type,
                    body=body,
                    wa_timestamp=wa_time,
                )
            )
            if direction == "inbound" and body:
                cmp_ts = wa_time or datetime.now(timezone.utc)
                prev = leads_to_analyze.get(lead.id)
                if prev is None or cmp_ts >= prev[2]:
                    leads_to_analyze[lead.id] = (lead, body, cmp_ts)
            return True

        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                field = str(change.get("field") or "")
                value = change.get("value") or {}
                if field and field not in fields_seen:
                    fields_seen.append(field)

                meta_phone = (value.get("metadata") or {}).get("display_phone_number")
                business_digits = _configured_business_digits([meta_phone] if meta_phone else None)

                contacts_map: dict[str, str] = {}
                for c in value.get("contacts", []):
                    c_digits = _phone_digits(c.get("wa_id") or c.get("phone_number"))
                    c_name = (c.get("profile") or {}).get("name") or c.get("full_name") or c.get("name")
                    if c_digits and c_name:
                        contacts_map[c_digits] = str(c_name)

                # 1. Standard Cloud API messages (with direction check if business phone sends)
                for item in value.get("messages", []):
                    resolved = _resolve_direction_and_customer(item, business_digits)
                    if not resolved:
                        continue
                    direction, _ = resolved
                    src = "smb_echo" if direction == "outbound" else "cloud_inbound"
                    if _store_item(
                        item,
                        business_digits=business_digits,
                        contacts_map=contacts_map,
                        force_direction=None,
                        msg_source=src,
                        lead_source="whatsapp_coexistence" if direction == "outbound" else "whatsapp",
                    ):
                        if direction == "outbound":
                            echoes_saved += 1
                        else:
                            inbound_saved += 1

                # 2. WhatsApp Business App Coexistence echoes
                for echo in value.get("smb_message_echoes") or value.get("message_echoes") or []:
                    if _store_item(
                        echo,
                        business_digits=business_digits,
                        contacts_map=contacts_map,
                        force_direction="outbound",
                        msg_source="smb_echo",
                        lead_source="whatsapp_coexistence",
                    ):
                        echoes_saved += 1

                # 3. Optional Historical Chat Synchronisation (Coexistence `history`)
                history_chunks = list(value.get("history") or [])
                if not history_chunks and (field == "history" or value.get("threads")):
                    history_chunks = [value]
                for chunk in history_chunks:
                    threads = list(chunk.get("threads") or [])
                    flat_msgs = list(chunk.get("messages") or [])
                    if not threads and flat_msgs:
                        threads = [{"messages": flat_msgs}]
                    for thread in threads:
                        thread_cust = thread.get("id") or thread.get("wa_id") or thread.get("phone")
                        for hmsg in thread.get("messages") or []:
                            if _store_item(
                                hmsg,
                                business_digits=business_digits,
                                contacts_map=contacts_map,
                                force_direction=None,
                                msg_source="smb_history",
                                lead_source="whatsapp_history",
                                thread_customer=thread_cust,
                            ):
                                history_saved += 1

                # 4. Contact State Synchronisation (`smb_app_state_sync`)
                sync_items = list(value.get("state_sync") or [])
                if not sync_items and field == "smb_app_state_sync":
                    sync_items = list(value.get("contacts") or [])
                for item in sync_items:
                    contact_obj = item.get("contact") if isinstance(item.get("contact"), dict) else item
                    sync_phone = (
                        contact_obj.get("phone_number")
                        or contact_obj.get("phone")
                        or contact_obj.get("wa_id")
                    )
                    if not sync_phone or _phone_digits(sync_phone) in business_digits:
                        continue
                    sync_name = (
                        contact_obj.get("full_name")
                        or contact_obj.get("first_name")
                        or (contact_obj.get("profile") or {}).get("name")
                        or contact_obj.get("name")
                    )
                    if _single_user_lock_active() and not _matches_target_lead(
                        str(sync_phone), str(sync_name) if sync_name else None
                    ):
                        continue
                    get_or_create_lead(
                        db,
                        str(sync_phone),
                        str(sync_name).strip() if sync_name else None,
                        source="whatsapp_coexistence",
                        update_name=True,
                    )
                    contacts_synced += 1

        # Classify any leads whose inbound chat messages arrived in this payload
        for lead_obj, body_text, _ in leads_to_analyze.values():
            cat, intent, sent, kws, summary, prod = await analyse_text_with_optional_gemini(body_text)
            lead_obj.category, lead_obj.intent, lead_obj.sentiment = cat, intent, sent
            lower_b = (body_text or "").lower()
            if cat == "Hot" or any(w in lower_b for w in ("urgent", "asap", "refund", "damaged")):
                lead_obj.urgency = "high"
            elif cat == "Warm":
                lead_obj.urgency = "medium"
            else:
                lead_obj.urgency = "low"
            lead_obj.keywords = json.dumps(kws)
            if summary:
                lead_obj.ai_summary = summary
                lead_obj.insight_summary = summary
            if prod and not lead_obj.product_interest:
                lead_obj.product_interest = prod
            if lead_obj.next_follow_up is None:
                hrs = 2 if cat == "Hot" else (24 if cat == "Warm" else 72)
                lead_obj.next_follow_up = datetime.now(timezone.utc) + timedelta(hours=hrs)

        total_saved = inbound_saved + echoes_saved + history_saved
        db.add(
            WebhookEvent(
                event_key=event_key,
                field=",".join(fields_seen) or "messages",
                events_count=total_saved + contacts_synced,
                summary=(
                    f"inbound={inbound_saved}, echoes={echoes_saved}, "
                    f"history={history_saved}, contacts={contacts_synced}, skipped={duplicates_skipped}"
                ),
            )
        )
        db.commit()

    return {
        "status": "received",
        "messages_saved": total_saved,
        "inbound_saved": inbound_saved,
        "echoes_saved": echoes_saved,
        "history_saved": history_saved,
        "contacts_synced": contacts_synced,
        "duplicates_skipped": duplicates_skipped,
        "duplicate_event": False,
        "auto_replies": False,
    }


def _single_user_lock_active() -> bool:
    flag = os.getenv("SINGLE_USER_LOCK_ENABLED", "false").strip().lower() in ("1", "true", "yes", "on")
    return flag or bool(os.getenv("TARGET_LEAD_PHONE", "").strip() or os.getenv("TARGET_LEAD_NAME", "").strip())


def _matches_target_lead(phone: Optional[str], name: Optional[str] = None) -> bool:
    target_phone = _phone_digits(os.getenv("TARGET_LEAD_PHONE", ""))
    if target_phone and _phone_digits(phone) == target_phone:
        return True
    target_name = os.getenv("TARGET_LEAD_NAME", "").strip().casefold()
    if target_name and name and name.strip().casefold() == target_name:
        return True
    return False


def _valid_ycloud_sig(raw: bytes, header: str, secret: str) -> bool:
    if not secret or not header:
        return False
    parts = dict(item.split("=", 1) for item in header.split(",") if "=" in item)
    ts, sig = parts.get("t", "").strip(), parts.get("s", "").strip()
    if not ts or not sig or not ts.isdigit():
        return False
    tol = int(os.getenv("YCLOUD_SIGNATURE_TOLERANCE_SECONDS", "300"))
    if tol > 0 and abs(int(datetime.now(timezone.utc).timestamp()) - int(ts)) > tol:
        return False
    expected = hmac.new(secret.encode("utf-8"), f"{ts}.".encode("utf-8") + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(sig, expected)


@app.post("/webhooks/whatsapp")
async def receive_webhook(
    request: Request, x_hub_signature_256: Optional[str] = Header(default=None)
):
    raw = await request.body()
    app_sec = os.getenv("WHATSAPP_APP_SECRET", APP_SECRET)
    if app_sec:
        expected = "sha256=" + hmac.new(app_sec.encode(), raw, hashlib.sha256).hexdigest()
        if not x_hub_signature_256 or not hmac.compare_digest(expected, x_hub_signature_256):
            raise HTTPException(status_code=401, detail="Invalid webhook signature")

    payload = json.loads(raw or b"{}")
    # Deliberately no outbound send API call: all replies remain manual in WhatsApp Business App.
    return await _ingest_meta_payload(payload, source_hint="meta_webhook")


@app.post("/webhooks/ycloud")
async def receive_ycloud_webhook(
    request: Request, ycloud_signature: Optional[str] = Header(default=None, alias="YCloud-Signature")
):
    """Receive YCloud Coexistence events (`inbound`, `smb.message.echoes`, `smb.history`, `state.sync`)."""
    raw = await request.body()
    yc_secret = os.getenv("YCLOUD_WEBHOOK_SECRET", "").strip()
    if yc_secret and not _valid_ycloud_sig(raw, ycloud_signature or "", yc_secret):
        raise HTTPException(status_code=401, detail="Invalid YCloud signature")

    event = json.loads(raw or b"{}")
    ev_type = str(event.get("type") or "")
    ev_id = str(event.get("id") or "")
    changes: list[dict[str, Any]] = []
    biz_num = os.getenv("WHATSAPP_BUSINESS_NUMBER", BUSINESS_NUMBER) or os.getenv("WA_BUSINESS_NUMBER", "")

    if ev_type == "whatsapp.inbound_message.received":
        msg = event.get("whatsappInboundMessage") or event.get("data") or {}
        cname = (msg.get("customerProfile") or {}).get("name")
        cphone = msg.get("from")
        changes.append(
            {
                "field": "messages",
                "value": {
                    "metadata": {"display_phone_number": biz_num},
                    "contacts": [{"wa_id": cphone, "profile": {"name": cname}}] if cphone and cname else [],
                    "messages": [msg],
                },
            }
        )
    elif ev_type == "whatsapp.smb.message.echoes":
        echo = event.get("whatsappSmbMessageEcho") or event.get("whatsappMessage") or event.get("data") or {}
        changes.append(
            {
                "field": "smb_message_echoes",
                "value": {"metadata": {"display_phone_number": biz_num}, "smb_message_echoes": [echo]},
            }
        )
    elif ev_type == "whatsapp.smb.history":
        if isinstance(event.get("whatsappInboundMessage"), dict):
            msg = event["whatsappInboundMessage"]
            changes.append({"field": "history", "value": {"threads": [{"id": msg.get("from"), "messages": [msg]}]}})
        elif isinstance(event.get("whatsappMessage"), dict):
            msg = event["whatsappMessage"]
            changes.append(
                {
                    "field": "history",
                    "value": {
                        "metadata": {"display_phone_number": biz_num},
                        "threads": [{"id": msg.get("to"), "messages": [{**msg, "from_me": True}]}],
                    },
                }
            )
        else:
            hist = event.get("whatsappSmbHistory") or event.get("history") or {}
            changes.append({"field": "history", "value": {"metadata": {"display_phone_number": biz_num}, "history": [hist]}})
    elif ev_type == "whatsapp.smb.app.state.sync":
        sync = event.get("whatsappSmbAppStateSync") or event.get("appStateSync") or {}
        changes.append({"field": "smb_app_state_sync", "value": {"state_sync": sync.get("stateSync") or []}})

    if not changes:
        return {"status": "ignored", "auto_replies": False}

    meta_payload = {"id": ev_id or None, "entry": [{"changes": changes}]}
    return await _ingest_meta_payload(meta_payload, source_hint="ycloud_webhook")


@app.get("/api/leads")
def list_leads(
    category: Optional[str] = None,
    stage: Optional[str] = None,
    follow_up_status: Optional[str] = None,
    search: Optional[str] = None,
    _user: dict = Depends(require_auth),
):
    with SessionLocal() as db:
        stmt = select(Lead).order_by(Lead.updated_at.desc())
        if category in ("Hot", "Warm", "Cold"):
            stmt = stmt.where(Lead.category == category)
        if stage:
            stmt = stmt.where(Lead.stage == stage)
        if follow_up_status:
            stmt = stmt.where(Lead.follow_up_status == follow_up_status)
        if search:
            q = search.strip()
            stmt = stmt.where(
                (Lead.phone.ilike(f"%{q}%"))
                | (Lead.name.ilike(f"%{q}%"))
                | (Lead.keywords.ilike(f"%{q}%"))
                | (Lead.product_interest.ilike(f"%{q}%"))
            )
        leads = db.scalars(stmt).all()
        return [_serialize_lead(x, include_details=False) for x in leads]


@app.get("/api/leads/{lead_id}")
def lead_detail(lead_id: int, _user: dict = Depends(require_auth)):
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found")
        return _serialize_lead(lead, include_details=True)


@app.post("/api/leads/{lead_id}/remarks")
def add_remark(lead_id: int, data: RemarkIn, _user: dict = Depends(require_auth)):
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found")
        remark = Remark(lead_id=lead_id, text=data.text.strip(), author=data.author.strip() or "owner")
        db.add(remark)
        db.commit()
        db.refresh(remark)
        return {
            "id": remark.id,
            "lead_id": lead_id,
            "text": remark.text,
            "author": remark.author,
            "created_at": remark.created_at,
            "updated_at": remark.updated_at or remark.created_at,
        }


@app.patch("/api/leads/{lead_id}/remarks/{remark_id}")
def edit_remark(
    lead_id: int,
    remark_id: int,
    data: RemarkUpdate,
    _user: dict = Depends(require_auth),
):
    with SessionLocal() as db:
        remark = db.get(Remark, remark_id)
        if not remark or remark.lead_id != lead_id:
            raise HTTPException(404, "Remark not found")
        remark.text = data.text.strip()
        if data.author is not None:
            remark.author = data.author.strip() or remark.author
        remark.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(remark)
        return {
            "id": remark.id,
            "lead_id": lead_id,
            "text": remark.text,
            "author": remark.author,
            "created_at": remark.created_at,
            "updated_at": remark.updated_at,
        }


@app.delete("/api/leads/{lead_id}/remarks/{remark_id}")
def delete_remark(lead_id: int, remark_id: int, _user: dict = Depends(require_auth)):
    with SessionLocal() as db:
        remark = db.get(Remark, remark_id)
        if not remark or remark.lead_id != lead_id:
            raise HTTPException(404, "Remark not found")
        db.delete(remark)
        db.commit()
        return {"status": "deleted", "remark_id": remark_id}


@app.patch("/api/leads/{lead_id}")
def update_lead(lead_id: int, data: LeadUpdate, _user: dict = Depends(require_auth)):
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found")
        for key, value in data.model_dump(exclude_unset=True).items():
            setattr(lead, key, value)
        lead.updated_at = datetime.now(timezone.utc)
        db.commit()
        db.refresh(lead)
        return {"status": "updated", "lead_id": lead_id, "lead": _serialize_lead(lead)}


@app.get("/api/dashboard/summary")
def dashboard_summary(_user: dict = Depends(require_auth)):
    with SessionLocal() as db:
        leads = db.scalars(select(Lead)).all()
        total = len(leads)
        counts = {"Hot": 0, "Warm": 0, "Cold": 0}
        stages: dict[str, int] = {}
        sentiments = {"positive": 0, "neutral": 0, "negative": 0}
        follow_ups_due = 0
        keyword_counts: dict[str, int] = {}

        for x in leads:
            if x.category in counts:
                counts[x.category] += 1
            stages[x.stage] = stages.get(x.stage, 0) + 1
            if x.sentiment in sentiments:
                sentiments[x.sentiment] += 1
            if (x.follow_up_status or "pending") in ("pending", "overdue") and x.stage not in ("Converted", "Won", "Lost"):
                follow_ups_due += 1
            for kw in _parse_keywords(x.keywords):
                keyword_counts[kw] = keyword_counts.get(kw, 0) + 1

        top_keywords = [
            {"keyword": k, "count": v}
            for k, v in sorted(keyword_counts.items(), key=lambda item: (-item[1], item[0]))[:10]
        ]

        return {
            "total_leads": total,
            "categories": counts,
            "stages": stages,
            "sentiments": sentiments,
            "follow_ups_due": follow_ups_due,
            "top_keywords": top_keywords,
            "total_messages": db.scalar(select(func.count(Message.id))) or 0,
            "total_remarks": db.scalar(select(func.count(Remark.id))) or 0,
        }


# --- Manual Message Capture & Chat Export Importer (for pre-webhook history) ---
_ANDROID_LINE = re.compile(
    r"^(\d{1,2}/\d{1,2}/\d{2,4}),?\s+(\d{1,2}:\d{2}(?:\s*[apAP][mM])?)\s*[-–]\s*([^:]+?):\s*(.*)$"
)
_IOS_LINE = re.compile(
    r"^\[(\d{1,2}/\d{1,2}/\d{2,4}),?\s+(\d{1,2}:\d{2}(?::\d{2})?(?:\s*[apAP][mM])?)\]\s*([^:]+?):\s*(.*)$"
)


@app.post("/api/messages/capture")
async def capture_manual_message(data: DemoMessageIn, _user: dict = Depends(require_auth)):
    """Simulate a Meta webhook message or log an outgoing manual WhatsApp reply."""
    with SessionLocal() as db:
        lead = get_or_create_lead(db, data.phone.strip(), data.name)
        if data.direction == "inbound":
            cat, intent, sent, kws, summary, prod = await analyse_text_with_optional_gemini(data.text)
            lead.category, lead.intent, lead.sentiment = cat, intent, sent
            lead.keywords = json.dumps(kws)
            if summary:
                lead.ai_summary = summary
            if prod and not lead.product_interest:
                lead.product_interest = prod
            if lead.next_follow_up is None:
                hrs = 2 if cat == "Hot" else (24 if cat == "Warm" else 72)
                lead.next_follow_up = datetime.now(timezone.utc) + timedelta(hours=hrs)
        lead.updated_at = datetime.now(timezone.utc)
        msg = Message(
            whatsapp_message_id=f"manual_{os.urandom(6).hex()}",
            lead=lead,
            direction=data.direction,
            source="manual",
            message_type="text",
            body=data.text.strip(),
            wa_timestamp=datetime.now(timezone.utc),
        )
        db.add(msg)
        db.commit()
        return {"status": "saved", "lead": _serialize_lead(lead, include_details=True)}


@app.post("/api/messages/import-export")
def import_chat_export(data: ChatExportImportIn, _user: dict = Depends(require_auth)):
    """Import exported WhatsApp .txt history (pre-webhook chats) into a lead thread."""
    owner_lower = data.owner_name.strip().lower()
    parsed: list[tuple[str, str]] = []
    for raw_line in data.export_text.splitlines():
        line = raw_line.strip("\ufeff\r")
        m = _ANDROID_LINE.match(line) or _IOS_LINE.match(line)
        if m:
            _, _, sender, body = m.groups()
            direction = "outbound" if (owner_lower and owner_lower in sender.lower()) else "inbound"
            parsed.append((direction, body.strip()))
        elif parsed and line:
            prev_dir, prev_body = parsed[-1]
            parsed[-1] = (prev_dir, f"{prev_body}\n{line}")

    if not parsed:
        raise HTTPException(400, "No WhatsApp exported chat lines recognized.")

    imported = 0
    with SessionLocal() as db:
        lead = get_or_create_lead(db, data.phone.strip(), source="whatsapp_export")
        last_inbound = ""
        for direction, body in parsed:
            sig = hashlib.sha256(f"{data.phone}|{direction}|{body}".encode()).hexdigest()[:24]
            wamid = f"export_{sig}"
            if db.scalar(select(Message.id).where(Message.whatsapp_message_id == wamid)):
                continue
            db.add(
                Message(
                    whatsapp_message_id=wamid,
                    lead=lead,
                    direction=direction,
                    source="whatsapp_export",
                    message_type="text",
                    body=body,
                )
            )
            if direction == "inbound":
                last_inbound = body
            imported += 1
        if last_inbound:
            cat, intent, sent, kws, summary, prod = analyse_text_baseline(last_inbound)
            lead.category, lead.intent, lead.sentiment = cat, intent, sent
            lead.keywords = json.dumps(kws)
            if summary:
                lead.ai_summary = summary
            if prod and not lead.product_interest:
                lead.product_interest = prod
        lead.updated_at = datetime.now(timezone.utc)
        db.commit()
    return {"status": "imported", "messages_imported": imported}


@app.get("/api/coexistence/status")
def coexistence_status(_user: dict = Depends(require_auth)):
    biz_num = os.getenv("WHATSAPP_BUSINESS_NUMBER", BUSINESS_NUMBER) or os.getenv("WA_BUSINESS_NUMBER", "")
    phone_id = os.getenv("WHATSAPP_PHONE_NUMBER_ID", PHONE_NUMBER_ID)
    with SessionLocal() as db:
        rows = db.execute(
            select(Message.source, func.count(Message.id)).group_by(Message.source)
        ).all()
        counts = {str(src or "cloud_inbound"): int(cnt) for src, cnt in rows}
        recent_events = db.scalars(
            select(WebhookEvent).order_by(WebhookEvent.received_at.desc()).limit(10)
        ).all()
        total_leads = db.scalar(select(func.count(Lead.id))) or 0
        total_events = db.scalar(select(func.count(WebhookEvent.id))) or 0

    return {
        "coexistence_mode": "manual_chat_sync_only",
        "auto_replies": False,
        "requires_embedded_signup": True,
        "embedded_signup_note": (
            "Meta Coexistence requires onboarding via Meta Embedded Signup through an eligible "
            "Meta Solution Partner or Tech Provider (e.g. YCloud / 360dialog), not just pasting "
            "a static phone number and token. History sharing during onboarding is optional."
        ),
        "verify_token_configured": bool(os.getenv("WHATSAPP_VERIFY_TOKEN", VERIFY_TOKEN)),
        "app_secret_configured": bool(os.getenv("WHATSAPP_APP_SECRET", APP_SECRET)),
        "ycloud_webhook_configured": bool(os.getenv("YCLOUD_WEBHOOK_SECRET", "")),
        "single_user_lock_enabled": _single_user_lock_active(),
        "target_lead_phone": os.getenv("TARGET_LEAD_PHONE", ""),
        "target_lead_name": os.getenv("TARGET_LEAD_NAME", ""),
        "manual_chat_only": os.getenv("MANUAL_CHAT_ONLY", "true").lower() in ("1", "true", "yes", "on"),
        "business_number_configured": bool(biz_num),
        "business_number": biz_num,
        "phone_number_id_configured": bool(phone_id),
        "embedded_signup_provider": os.getenv("EMBEDDED_SIGNUP_PROVIDER", EMBEDDED_SIGNUP_PROVIDER),
        "embedded_signup_config_id": os.getenv("EMBEDDED_SIGNUP_CONFIG_ID", EMBEDDED_SIGNUP_CONFIG_ID),
        "counts": {
            "cloud_inbound": counts.get("cloud_inbound", 0),
            "smb_echo": counts.get("smb_echo", 0),
            "smb_history": counts.get("smb_history", 0),
            "manual": counts.get("manual", 0),
            "whatsapp_export": counts.get("whatsapp_export", 0),
            "total_leads": total_leads,
            "total_webhook_events": total_events,
        },
        "recent_events": [
            {
                "id": ev.id,
                "event_key": ev.event_key,
                "field": ev.field,
                "events_count": ev.events_count,
                "summary": ev.summary,
                "received_at": ev.received_at,
            }
            for ev in recent_events
        ],
    }


@app.post("/api/coexistence/simulate")
async def simulate_coexistence_sync(data: CoexistenceSimIn, _user: dict = Depends(require_auth)):
    """Simulate official Meta Coexistence webhooks (inbound, SMB app echoes, history, contacts)."""
    digits = _phone_digits(data.phone)
    biz_num = (
        os.getenv("WHATSAPP_BUSINESS_NUMBER", BUSINESS_NUMBER)
        or os.getenv("WA_BUSINESS_NUMBER", "")
        or "+919800000000"
    )
    biz_digits = _phone_digits(biz_num)
    now_ts = int(datetime.now(timezone.utc).timestamp())
    rand_tag = os.urandom(4).hex()
    cust_name = (data.name or "Neha Kapoor").strip()

    changes: list[dict[str, Any]] = []
    if data.scenario in ("history_and_contacts", "full_demo"):
        changes.append(
            {
                "field": "smb_app_state_sync",
                "value": {
                    "metadata": {"display_phone_number": biz_digits},
                    "state_sync": [
                        {
                            "type": "contact",
                            "action": "add",
                            "contact": {"full_name": cust_name, "phone_number": digits},
                        }
                    ],
                },
            }
        )
        changes.append(
            {
                "field": "history",
                "value": {
                    "metadata": {"display_phone_number": biz_digits},
                    "history": [
                        {
                            "metadata": {"phase": 1, "progress": 100},
                            "threads": [
                                {
                                    "id": digits,
                                    "messages": [
                                        {
                                            "id": f"wamid.hist_in_{rand_tag}",
                                            "from": digits,
                                            "to": biz_digits,
                                            "timestamp": str(now_ts - 86400),
                                            "type": "text",
                                            "text": {"body": "Hi! Looking for custom festive hamper options."},
                                        },
                                        {
                                            "id": f"wamid.hist_out_{rand_tag}",
                                            "from": biz_digits,
                                            "to": digits,
                                            "timestamp": str(now_ts - 86100),
                                            "type": "text",
                                            "text": {"body": "Hello! Sharing our catalog and minimums from our WhatsApp app."},
                                        },
                                    ],
                                }
                            ],
                        }
                    ],
                },
            }
        )

    if data.scenario in ("inbound", "full_demo"):
        changes.append(
            {
                "field": "messages",
                "value": {
                    "metadata": {"display_phone_number": biz_digits},
                    "contacts": [{"wa_id": digits, "profile": {"name": cust_name}}],
                    "messages": [
                        {
                            "from": digits,
                            "id": f"wamid.live_{rand_tag}",
                            "timestamp": str(now_ts - 120),
                            "type": "text",
                            "text": {
                                "body": data.text
                                or "Urgent! Please send quotation for 60 custom gift boxes this week."
                            },
                        }
                    ],
                },
            }
        )

    if data.scenario in ("smb_echo", "full_demo"):
        changes.append(
            {
                "field": "smb_message_echoes",
                "value": {
                    "metadata": {"display_phone_number": biz_digits},
                    "smb_message_echoes": [
                        {
                            "from": biz_digits,
                            "to": digits,
                            "id": f"wamid.echo_{rand_tag}",
                            "timestamp": str(now_ts),
                            "type": "text",
                            "text": {
                                "body": data.text
                                if data.scenario == "smb_echo" and data.text
                                else "Sent quote & mockups on WhatsApp Business App — let us know when ready!"
                            },
                        }
                    ],
                },
            }
        )

    payload = {"id": f"sim_coex_{rand_tag}", "object": "whatsapp_business_account", "entry": [{"changes": changes}]}
    result = await _ingest_meta_payload(payload, source_hint="coexistence_sim")

    with SessionLocal() as db:
        lead = get_or_create_lead(db, digits)
        lead_out = _serialize_lead(lead, include_details=True)

    return {"simulation": result, "lead": lead_out}


@app.post("/api/coexistence/privacy")
def update_privacy_lock(data: PrivacyConfigIn, _user: dict = Depends(require_auth)):
    """Toggle single-lead privacy lock and manual-chat-only guard at runtime."""
    os.environ["SINGLE_USER_LOCK_ENABLED"] = "true" if data.single_user_lock_enabled else "false"
    os.environ["TARGET_LEAD_PHONE"] = data.target_lead_phone.strip()
    os.environ["TARGET_LEAD_NAME"] = data.target_lead_name.strip()
    os.environ["MANUAL_CHAT_ONLY"] = "true" if data.manual_chat_only else "false"

    env_path = ROOT_DIR / ".env"
    if env_path.exists():
        lines = env_path.read_text(encoding="utf-8").splitlines()
        updates = {
            "SINGLE_USER_LOCK_ENABLED": os.environ["SINGLE_USER_LOCK_ENABLED"],
            "TARGET_LEAD_PHONE": os.environ["TARGET_LEAD_PHONE"],
            "TARGET_LEAD_NAME": os.environ["TARGET_LEAD_NAME"],
            "MANUAL_CHAT_ONLY": os.environ["MANUAL_CHAT_ONLY"],
        }
        seen = set()
        out = []
        for ln in lines:
            k = ln.split("=", 1)[0].strip() if "=" in ln and not ln.strip().startswith("#") else ""
            if k in updates:
                out.append(f"{k}={updates[k]}")
                seen.add(k)
            else:
                out.append(ln)
        for k, v in updates.items():
            if k not in seen:
                out.append(f"{k}={v}")
        env_path.write_text("\n".join(out) + "\n", encoding="utf-8")

    return {
        "status": "updated",
        "single_user_lock_enabled": _single_user_lock_active(),
        "target_lead_phone": os.environ["TARGET_LEAD_PHONE"],
        "target_lead_name": os.environ["TARGET_LEAD_NAME"],
        "manual_chat_only": os.environ["MANUAL_CHAT_ONLY"] == "true",
    }
