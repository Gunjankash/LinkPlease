import os
import hmac
import hashlib

from dotenv import load_dotenv

from fastapi import FastAPI, Depends, Header, HTTPException, Request
from pydantic import BaseModel

from sqlalchemy.orm import Session
from sqlalchemy.exc import IntegrityError

from database import engine, Base, SessionLocal
import models


# ============================================================
# Configuration
# ============================================================

load_dotenv()

PSEUDOGRAM_API_KEY = os.getenv(
    "PSEUDOGRAM_API_KEY",
    ""
)

WEBHOOK_SECRET = os.getenv(
    "WEBHOOK_SECRET",
    ""
)


# ============================================================
# Database
# ============================================================

Base.metadata.create_all(bind=engine)


def get_db():
    db = SessionLocal()

    try:
        yield db
    finally:
        db.close()


def get_stats_row(db: Session):

    stats = (
        db.query(models.Stats)
        .first()
    )

    if stats is None:

        stats = models.Stats(
            duplicates_blocked=0
        )

        db.add(stats)
        db.flush()

    return stats


# ============================================================
# FastAPI
# ============================================================

app = FastAPI(
    title="LinkPlease Tech Intern Assignment"
)


# ============================================================
# Request Models
# ============================================================

class RuleCreate(BaseModel):
    keyword: str
    dm_message: str


class WebhookEvent(BaseModel):
    event_id: str
    event_type: str
    sent_at: str
    data: dict


# ============================================================
# Root
# ============================================================

@app.get("/")
def root():

    return {
        "status": "ok",
        "message": "LinkPlease backend is running"
    }


# ============================================================
# TEMPORARY KEY DIAGNOSTIC
# ============================================================

@app.get("/debug-key")
def debug_key():

    key = os.getenv(
        "PSEUDOGRAM_API_KEY",
        ""
    )

    return {
        "configured": bool(key),
        "key_length": len(key),
        "key_fingerprint": hashlib.sha256(
            key.encode("utf-8")
        ).hexdigest()
    }


@app.post("/debug-signature")
async def debug_signature(
    request: Request,
    x_pseudogram_signature: str | None = Header(
        default=None,
        alias="X-PseudoGram-Signature"
    )
):

    raw_body = await request.body()

    # Webhook signatures must use WEBHOOK_SECRET
    key = os.getenv(
        "WEBHOOK_SECRET",
        ""
    )

    expected_hash = hmac.new(
        key.encode("utf-8"),
        raw_body,
        hashlib.sha256
    ).hexdigest()

    expected = (
        "sha256=" + expected_hash
    )

    return {
        "header_received":
            x_pseudogram_signature is not None,

        "header_length":
            len(x_pseudogram_signature or ""),

        "expected_length":
            len(expected),

        "signature_matches":
            hmac.compare_digest(
                expected,
                (x_pseudogram_signature or "").strip()
            ),

        "body_bytes":
            len(raw_body)
    }


# ============================================================
# Create Rule
# ============================================================

@app.post(
    "/rules",
    status_code=201
)
def create_rule(
    rule: RuleCreate,
    db: Session = Depends(get_db)
):

    keyword = rule.keyword.strip()
    message = rule.dm_message.strip()

    if not keyword:

        raise HTTPException(
            status_code=400,
            detail="keyword cannot be empty"
        )

    if not message:

        raise HTTPException(
            status_code=400,
            detail="dm_message cannot be empty"
        )

    new_rule = models.Rule(
        keyword=keyword,
        dm_message=rule.dm_message
    )

    db.add(new_rule)
    db.commit()
    db.refresh(new_rule)

    return {
        "rule_id": str(new_rule.id),
        "keyword": new_rule.keyword,
        "dm_message": new_rule.dm_message
    }


# ============================================================
# HMAC Verification
# ============================================================

def verify_webhook_signature(
    raw_body: bytes,
    signature: str | None
):

    if not WEBHOOK_SECRET:

        raise HTTPException(
            status_code=500,
            detail="WEBHOOK_SECRET is not configured"
        )

    if not signature:

        raise HTTPException(
            status_code=401,
            detail="Missing X-PseudoGram-Signature header"
        )

    expected_hash = hmac.new(
        WEBHOOK_SECRET.encode("utf-8"),
        raw_body,
        hashlib.sha256
    ).hexdigest()

    expected = (
        f"sha256={expected_hash}"
    )

    if not hmac.compare_digest(
        expected,
        signature.strip()
    ):

        raise HTTPException(
            status_code=401,
            detail="Invalid webhook signature"
        )


# ============================================================
# Webhook
# ============================================================

@app.post("/webhook")
async def webhook(
    request: Request,
    event: WebhookEvent,
    x_pseudogram_signature: str | None = Header(
        default=None,
        alias="X-PseudoGram-Signature"
    ),
    db: Session = Depends(get_db)
):

    # --------------------------------------------------------
    # 1. Verify raw request body
    # --------------------------------------------------------

    raw_body = await request.body()

    verify_webhook_signature(
        raw_body,
        x_pseudogram_signature
    )

    # --------------------------------------------------------
    # 2. Check event duplication
    # --------------------------------------------------------

    existing_event = (
        db.query(models.Event)
        .filter(
            models.Event.event_id
            == event.event_id
        )
        .first()
    )

    if existing_event:

        return {
            "status": "duplicate",
            "event_id": event.event_id
        }

    # --------------------------------------------------------
    # 3. Store event
    # --------------------------------------------------------

    new_event = models.Event(
        event_id=event.event_id,
        event_type=event.event_type
    )

    db.add(new_event)

    try:

        db.flush()

    except IntegrityError:

        db.rollback()

        return {
            "status": "duplicate",
            "event_id": event.event_id
        }

    # --------------------------------------------------------
    # 4. Handle comment.deleted
    # --------------------------------------------------------

    if event.event_type == "comment.deleted":

        comment_id = event.data.get(
            "comment_id"
        )

        if comment_id:

            existing_deleted = (
                db.query(models.DeletedComment)
                .filter(
                    models.DeletedComment.comment_id
                    == comment_id
                )
                .first()
            )

            if not existing_deleted:

                deleted_comment = (
                    models.DeletedComment(
                        comment_id=comment_id
                    )
                )

                db.add(deleted_comment)

            pending = (
                db.query(models.Delivery)
                .filter(
                    models.Delivery.comment_id
                    == comment_id,
                    models.Delivery.status
                    == "queued"
                )
                .all()
            )

            for delivery in pending:

                delivery.status = "cancelled"

                delivery.next_attempt_at = None

        db.commit()

        return {
            "status": "ignored",
            "event_id": event.event_id
        }

    # --------------------------------------------------------
    # 5. Ignore unknown event types
    # --------------------------------------------------------

    if event.event_type != "comment.created":

        db.commit()

        return {
            "status": "ignored",
            "event_id": event.event_id
        }

    # --------------------------------------------------------
    # 6. Extract comment information
    # --------------------------------------------------------

    comment_text = event.data.get(
        "text",
        ""
    )

    comment_id = event.data.get(
        "comment_id"
    )

    user_data = (
        event.data.get("from")
        or {}
    )

    user_id = user_data.get(
        "user_id"
    )

    if not comment_id or not user_id:

        db.rollback()

        raise HTTPException(
            status_code=422,
            detail=(
                "comment_id and user_id "
                "are required"
            )
        )

    # --------------------------------------------------------
    # 7. Check whether comment was already deleted
    # --------------------------------------------------------

    deleted_comment = (
        db.query(models.DeletedComment)
        .filter(
            models.DeletedComment.comment_id
            == comment_id
        )
        .first()
    )

    if deleted_comment:

        db.commit()

        return {
            "status": "ignored",
            "event_id": event.event_id
        }

    # --------------------------------------------------------
    # 8. Find matching rules
    # --------------------------------------------------------

    rules = (
        db.query(models.Rule)
        .all()
    )

    queued_rules = []
    duplicates_blocked = 0

    normalized_comment = (
        comment_text.casefold()
    )

    for rule in rules:

        if (
            rule.keyword.casefold()
            not in normalized_comment
        ):
            continue

        existing_delivery = (
            db.query(models.Delivery)
            .filter(
                models.Delivery.rule_id
                == rule.id,
                models.Delivery.user_id
                == user_id
            )
            .first()
        )

        if existing_delivery:

            duplicates_blocked += 1

            continue

        delivery = models.Delivery(
            rule_id=rule.id,
            user_id=user_id,
            comment_id=comment_id,
            status="queued",
            attempts=0,
            dm_id=None,
            next_attempt_at=None
        )

        try:

            with db.begin_nested():

                db.add(delivery)
                db.flush()

            queued_rules.append(
                rule.id
            )

        except IntegrityError:

            duplicates_blocked += 1

    # --------------------------------------------------------
    # 9. Update duplicate statistics
    # --------------------------------------------------------

    stats_row = get_stats_row(db)

    stats_row.duplicates_blocked += (
        duplicates_blocked
    )

    # --------------------------------------------------------
    # 10. Commit
    # --------------------------------------------------------

    db.commit()

    # --------------------------------------------------------
    # 11. Return immediately
    # --------------------------------------------------------

    return {
        "status": "queued",
        "event_id": event.event_id,
        "comment_id": comment_id,
        "user_id": user_id,
        "queued_rules": queued_rules,
        "duplicates_blocked": duplicates_blocked
    }


# ============================================================
# Statistics
# ============================================================

@app.get("/stats")
def stats(
    db: Session = Depends(get_db)
):

    sent = (
        db.query(models.Delivery)
        .filter(
            models.Delivery.status
            == "delivered"
        )
        .count()
    )

    failed = (
        db.query(models.Delivery)
        .filter(
            models.Delivery.status
            == "failed"
        )
        .count()
    )

    queued = (
        db.query(models.Delivery)
        .filter(
            models.Delivery.status
            == "queued"
        )
        .count()
    )

    stats_row = get_stats_row(db)

    db.commit()

    return {
        "sent": sent,
        "failed": failed,
        "queued": queued,
        "duplicates_blocked":
            stats_row.duplicates_blocked
    }