"""ORM mapping for the existing ``support_app`` schema.

These classes map tables that already exist in Lakebase -- the app never issues
DDL.  Column types below were taken from the live schema; keep them in sync if the
tables change.
"""

from __future__ import annotations

from sqlalchemy import (
    BigInteger,
    Column,
    DateTime,
    ForeignKey,
    Identity,
    String,
    Text,
)
from sqlalchemy.orm import declarative_base, relationship

Base = declarative_base()

SCHEMA = "support_app"


class Ticket(Base):

    __tablename__ = "tickets"
    __table_args__ = {"schema": SCHEMA}

    # GENERATED ALWAYS: Postgres rejects an explicit value outright, so the column
    # must stay out of every INSERT.  Declaring the Identity tells SQLAlchemy to
    # omit it and read the assigned value back via RETURNING.
    ticket_id = Column(BigInteger, Identity(always=True), primary_key=True)

    title = Column(Text, nullable=False)
    description = Column(Text, nullable=False)
    status = Column(String(30), nullable=False)
    priority = Column(String(20), nullable=False)
    category = Column(String(50))
    created_by = Column(String(100))
    assigned_to = Column(String(100))
    created_at = Column(DateTime, nullable=False)
    modified_at = Column(DateTime)
    modified_by = Column(String(100))
    resolution_summary = Column(Text)

    messages = relationship(
        "TicketMessage",
        back_populates="ticket",
        cascade="all, delete",
        # The FK carries ON DELETE CASCADE, so let Postgres remove the thread in
        # one statement instead of loading every message to delete it row by row.
        passive_deletes=True,
        order_by="TicketMessage.created_at",
    )


class TicketMessage(Base):

    __tablename__ = "ticket_messages"
    __table_args__ = {"schema": SCHEMA}

    message_id = Column(BigInteger, Identity(always=True), primary_key=True)

    ticket_id = Column(
        BigInteger,
        ForeignKey(f"{SCHEMA}.tickets.ticket_id", ondelete="CASCADE"),
        nullable=False,
    )

    message_text = Column(Text, nullable=False)
    author = Column(String(100))
    created_at = Column(DateTime, nullable=False)

    ticket = relationship("Ticket", back_populates="messages")
