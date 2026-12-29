import hashlib
import hmac
import json
import os
import re
from datetime import datetime, timezone
from typing import Optional

from dotenv import load_dotenv
from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import (DateTime, ForeignKey, Integer, String, Text, create_engine,
                        select, func)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL", "sqlite:///./smartlead.db")
VERIFY_TOKEN = os.getenv("WHATSAPP_VERIFY_TOKEN", "")
APP_SECRET = os.getenv("WHATSAPP_APP_SECRET", "")

connect_args = {"check_same_thread": False} if DATABASE_URL.startswith("sqlite") else {}
engine = create_engine(DATABASE_URL, connect_args=connect_args, pool_pre_ping=True)
SessionLocal = sessionmaker(bind=engine, autoflush=False, expire_on_commit=False)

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
    stage: Mapped[str] = mapped_column(String(32), default="New")
    assigned_to: Mapped[Optional[str]] = mapped_column(String(120), nullable=True)
    next_follow_up: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc), onupdate=lambda: datetime.now(timezone.utc))
    messages: Mapped[list["Message"]] = relationship(back_populates="lead", cascade="all, delete-orphan")
    remarks: Mapped[list["Remark"]] = relationship(back_populates="lead", cascade="all, delete-orphan")

class Message(Base):
    __tablename__ = "messages"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    whatsapp_message_id: Mapped[Optional[str]] = mapped_column(String(160), unique=True, nullable=True, index=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    direction: Mapped[str] = mapped_column(String(12), default="inbound")
    message_type: Mapped[str] = mapped_column(String(32), default="text")
    body: Mapped[str] = mapped_column(Text, default="")
    wa_timestamp: Mapped[Optional[datetime]] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    lead: Mapped[Lead] = relationship(back_populates="messages")

class Remark(Base):
    __tablename__ = "remarks"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    lead_id: Mapped[int] = mapped_column(ForeignKey("leads.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    author: Mapped[str] = mapped_column(String(120), default="team")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    lead: Mapped[Lead] = relationship(back_populates="remarks")

class RemarkIn(BaseModel):
    text: str = Field(min_length=1, max_length=4000)
    author: str = Field(default="team", max_length=120)

class LeadUpdate(BaseModel):
    name: Optional[str] = None
    stage: Optional[str] = None
    assigned_to: Optional[str] = None
    next_follow_up: Optional[datetime] = None

app = FastAPI(title="WA SmartLead AI", version="0.1.0",
              description="WhatsApp Cloud API message capture and lead qualification for O-Mission Crafting")
Base.metadata.create_all(bind=engine)

HOT_TERMS = ("price", "pricing", "buy", "purchase", "order", "quotation", "quote", "urgent", "book", "interested")
WARM_TERMS = ("details", "information", "catalog", "available", "cost", "options", "demo")

def analyse_text(text: str):
    value = (text or "").lower()
    hot = sum(term in value for term in HOT_TERMS)
    warm = sum(term in value for term in WARM_TERMS)
    intent = "purchase_or_quote" if hot else ("product_information" if warm else "general_enquiry")
    sentiment = "positive" if any(w in value for w in ("interested", "thanks", "great", "yes", "like")) else "negative" if any(w in value for w in ("not interested", "cancel", "bad", "problem")) else "neutral"
    category = "Hot" if hot >= 1 else "Warm" if warm >= 1 else "Cold"
    return category, intent, sentiment

def get_or_create_lead(db, phone: str, name: Optional[str] = None):
    lead = db.scalar(select(Lead).where(Lead.phone == phone))
    if lead is None:
        lead = Lead(phone=phone, name=name)
        db.add(lead)
        db.flush()
    elif name and not lead.name:
        lead.name = name
    return lead

@app.get("/health")
def health():
    return {"status": "ok", "service": "wa-smartlead-ai", "auto_replies": False}

@app.get("/webhooks/whatsapp", response_class=PlainTextResponse)
def verify_webhook(
    mode: Optional[str] = Query(default=None, alias="hub.mode"),
    token: Optional[str] = Query(default=None, alias="hub.verify_token"),
    challenge: Optional[str] = Query(default=None, alias="hub.challenge"),
):
    if mode == "subscribe" and VERIFY_TOKEN and hmac.compare_digest(token or "", VERIFY_TOKEN):
        return challenge or ""
    raise HTTPException(status_code=403, detail="Webhook verification failed")

@app.post("/webhooks/whatsapp")
async def receive_webhook(request: Request, x_hub_signature_256: Optional[str] = Header(default=None)):
    raw = await request.body()
    if APP_SECRET:
        expected = "sha256=" + hmac.new(APP_SECRET.encode(), raw, hashlib.sha256).hexdigest()
        if not x_hub_signature_256 or not hmac.compare_digest(expected, x_hub_signature_256):
            raise HTTPException(status_code=401, detail="Invalid webhook signature")
    payload = json.loads(raw or b"{}")
    saved = 0
    with SessionLocal() as db:
        for entry in payload.get("entry", []):
            for change in entry.get("changes", []):
                value = change.get("value", {})
                contacts = {c.get("wa_id"): c.get("profile", {}).get("name") for c in value.get("contacts", [])}
                for item in value.get("messages", []):
                    phone = item.get("from")
                    if not phone:
                        continue
                    message_id = item.get("id")
                    if message_id and db.scalar(select(Message.id).where(Message.whatsapp_message_id == message_id)):
                        continue
                    msg_type = item.get("type", "unknown")
                    body = item.get("text", {}).get("body", "") if msg_type == "text" else f"[{msg_type} message]"
                    lead = get_or_create_lead(db, phone, contacts.get(phone))
                    category, intent, sentiment = analyse_text(body)
                    lead.category, lead.intent, lead.sentiment = category, intent, sentiment
                    lead.updated_at = datetime.now(timezone.utc)
                    timestamp = item.get("timestamp")
                    wa_time = datetime.fromtimestamp(int(timestamp), timezone.utc) if timestamp else None
                    db.add(Message(whatsapp_message_id=message_id, lead=lead, direction="inbound",
                                   message_type=msg_type, body=body, wa_timestamp=wa_time))
                    saved += 1
        db.commit()
    # Deliberately no send-message API call: all replies remain manual.
    return {"status": "received", "messages_saved": saved, "auto_replies": False}

@app.get("/api/leads")
def list_leads(category: Optional[str] = None, search: Optional[str] = None):
    with SessionLocal() as db:
        stmt = select(Lead).order_by(Lead.updated_at.desc())
        if category in ("Hot", "Warm", "Cold"):
            stmt = stmt.where(Lead.category == category)
        if search:
            stmt = stmt.where((Lead.phone.contains(search)) | (Lead.name.contains(search)))
        leads = db.scalars(stmt).all()
        return [{"id": x.id, "name": x.name, "phone": x.phone, "category": x.category,
                 "intent": x.intent, "sentiment": x.sentiment, "stage": x.stage,
                 "assigned_to": x.assigned_to, "next_follow_up": x.next_follow_up,
                 "message_count": len(x.messages), "updated_at": x.updated_at} for x in leads]

@app.get("/api/leads/{lead_id}")
def lead_detail(lead_id: int):
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found")
        return {"id": lead.id, "name": lead.name, "phone": lead.phone, "source": lead.source,
                "category": lead.category, "intent": lead.intent, "sentiment": lead.sentiment,
                "stage": lead.stage, "assigned_to": lead.assigned_to, "next_follow_up": lead.next_follow_up,
                "messages": [{"id": m.id, "direction": m.direction, "type": m.message_type,
                              "body": m.body, "timestamp": m.wa_timestamp or m.created_at} for m in lead.messages],
                "remarks": [{"id": r.id, "text": r.text, "author": r.author, "created_at": r.created_at} for r in lead.remarks]}

@app.post("/api/leads/{lead_id}/remarks")
def add_remark(lead_id: int, data: RemarkIn):
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found")
        remark = Remark(lead_id=lead_id, text=data.text, author=data.author)
        db.add(remark)
        db.commit()
        db.refresh(remark)
        return {"id": remark.id, "lead_id": lead_id, "text": remark.text,
                "author": remark.author, "created_at": remark.created_at}

@app.patch("/api/leads/{lead_id}")
def update_lead(lead_id: int, data: LeadUpdate):
    with SessionLocal() as db:
        lead = db.get(Lead, lead_id)
        if not lead:
            raise HTTPException(404, "Lead not found")
        for key, value in data.model_dump(exclude_unset=True).items():
            setattr(lead, key, value)
        db.commit()
        return {"status": "updated", "lead_id": lead_id}

@app.get("/api/dashboard/summary")
def dashboard_summary():
    with SessionLocal() as db:
        total = db.scalar(select(func.count(Lead.id))) or 0
        counts = {c: db.scalar(select(func.count(Lead.id)).where(Lead.category == c)) or 0 for c in ("Hot", "Warm", "Cold")}
        return {"total_leads": total, "categories": counts,
                "total_messages": db.scalar(select(func.count(Message.id))) or 0,
                "total_remarks": db.scalar(select(func.count(Remark.id))) or 0}
