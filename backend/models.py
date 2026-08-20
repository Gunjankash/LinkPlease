from sqlalchemy import (
    Column,
    Integer,
    String,
    Text,
    DateTime,
    UniqueConstraint
)

from datetime import datetime

from database import Base


class Rule(Base):
    __tablename__ = "rules"

    id = Column(
        Integer,
        primary_key=True,
        index=True
    )

    keyword = Column(
        String(100),
        nullable=False
    )

    dm_message = Column(
        Text,
        nullable=False
    )


class Event(Base):
    __tablename__ = "events"

    id = Column(
        Integer,
        primary_key=True,
        index=True
    )

    event_id = Column(
        String(100),
        nullable=False,
        unique=True
    )

    event_type = Column(
        String(50),
        nullable=False
    )

    received_at = Column(
        DateTime,
        default=datetime.utcnow
    )


class DeletedComment(Base):
    __tablename__ = "deleted_comments"

    id = Column(
        Integer,
        primary_key=True,
        index=True
    )

    comment_id = Column(
        String(100),
        nullable=False,
        unique=True
    )

    deleted_at = Column(
        DateTime,
        default=datetime.utcnow
    )


class Delivery(Base):
    __tablename__ = "deliveries"

    id = Column(
        Integer,
        primary_key=True,
        index=True
    )

    rule_id = Column(
        Integer,
        nullable=False
    )

    user_id = Column(
        String(100),
        nullable=False
    )

    comment_id = Column(
        String(100),
        nullable=False
    )

    status = Column(
        String(30),
        nullable=False,
        default="queued"
    )

    dm_id = Column(
        String(100),
        nullable=True
    )

    attempts = Column(
        Integer,
        nullable=False,
        default=0
    )

    next_attempt_at = Column(
        DateTime,
        nullable=True
    )

    created_at = Column(
        DateTime,
        default=datetime.utcnow
    )

    updated_at = Column(
        DateTime,
        default=datetime.utcnow,
        onupdate=datetime.utcnow
    )

    __table_args__ = (
        UniqueConstraint(
            "rule_id",
            "user_id",
            name="unique_rule_user"
        ),
    )


class Stats(Base):
    __tablename__ = "stats"

    id = Column(
        Integer,
        primary_key=True
    )

    duplicates_blocked = Column(
        Integer,
        nullable=False,
        default=0
    )