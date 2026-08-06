"""Data access for tickets and their message threads.

None of these functions commit.  The caller owns the transaction boundary via
``db.session_scope()``, so a multi-step operation (add a message *and* stamp the
parent ticket) either lands completely or not at all.
"""

from __future__ import annotations

from datetime import datetime, timezone

import pandas as pd
from sqlalchemy import func, or_

from models import Ticket, TicketMessage

# Status values as written by this app.  Existing rows are the source of truth --
# run the "vocabulary" query in the README and align these if they differ, because
# a mismatch makes the dashboard metrics silently read zero.
STATUS_OPEN = "open"
STATUS_IN_PROGRESS = "in_progress"
STATUS_RESOLVED = "resolved"
STATUS_CLOSED = "closed"

STATUSES = [STATUS_OPEN, STATUS_IN_PROGRESS, STATUS_RESOLVED, STATUS_CLOSED]

PRIORITY_CRITICAL = "Critical"
PRIORITIES = ["Low", "Medium", "High", PRIORITY_CRITICAL]

TICKET_COLUMNS = [
    "ticket_id",
    "title",
    "status",
    "priority",
    "category",
    "created_by",
    "assigned_to",
    "created_at",
    "modified_at",
    "modified_by",
    "description",
    "resolution_summary",
]


def _now() -> datetime:
    """Timestamp for new rows.

    Naive UTC, because the mapped columns are ``TIMESTAMP WITHOUT TIME ZONE``.
    If introspection shows ``timestamptz``, drop the ``.replace()`` and switch the
    model columns to ``DateTime(timezone=True)`` -- this is the only place that
    needs to change.
    """
    return datetime.now(timezone.utc).replace(tzinfo=None)


# --------------------------------------------------------------------------- #
# Reads
# --------------------------------------------------------------------------- #

def get_metrics(session) -> dict:
    """Dashboard counters, in two round trips rather than one per counter."""
    by_status = dict(
        session.query(Ticket.status, func.count(Ticket.ticket_id))
        .group_by(Ticket.status)
        .all()
    )

    critical = (
        session.query(func.count(Ticket.ticket_id))
        .filter(Ticket.priority == PRIORITY_CRITICAL)
        .scalar()
    )

    return {
        "total": sum(by_status.values()),
        "open": by_status.get(STATUS_OPEN, 0),
        "progress": by_status.get(STATUS_IN_PROGRESS, 0),
        "resolved": by_status.get(STATUS_RESOLVED, 0),
        "critical": critical or 0,
        # Kept so the UI can surface statuses the constants above don't cover.
        "by_status": by_status,
    }


def distinct_values(session, column_name: str) -> list[str]:
    """Live vocabulary for a column, used to populate the sidebar filters.

    Reading these from the data rather than hardcoding them means the filters keep
    working whatever conventions the existing rows follow.
    """
    column = getattr(Ticket, column_name)

    rows = (
        session.query(column)
        .filter(column.isnot(None))
        .distinct()
        .order_by(column)
        .all()
    )

    return [row[0] for row in rows if row[0]]


def get_tickets(
    session,
    status=None,
    priority=None,
    category=None,
    assigned_to=None,
    search=None,
):
    """Tickets newest first, with all filtering pushed into SQL."""
    query = session.query(Ticket)

    if status:
        query = query.filter(Ticket.status.in_(status))

    if priority:
        query = query.filter(Ticket.priority.in_(priority))

    if category:
        query = query.filter(Ticket.category.in_(category))

    if assigned_to:
        query = query.filter(Ticket.assigned_to.in_(assigned_to))

    if search:
        pattern = f"%{search}%"
        query = query.filter(
            or_(
                Ticket.title.ilike(pattern),
                Ticket.description.ilike(pattern),
            )
        )

    return query.order_by(Ticket.created_at.desc().nulls_last()).all()


def get_ticket(session, ticket_id):
    return session.get(Ticket, ticket_id)


def get_messages(session, ticket_id):
    return (
        session.query(TicketMessage)
        .filter(TicketMessage.ticket_id == ticket_id)
        .order_by(TicketMessage.created_at)
        .all()
    )


# --------------------------------------------------------------------------- #
# Serialisation -- call these while the session is still open
# --------------------------------------------------------------------------- #

def ticket_to_dict(ticket) -> dict:
    return {column: getattr(ticket, column) for column in TICKET_COLUMNS}


def message_to_dict(message) -> dict:
    return {
        "message_id": message.message_id,
        "ticket_id": message.ticket_id,
        "author": message.author,
        "message_text": message.message_text,
        "created_at": message.created_at,
    }


def tickets_to_dataframe(tickets) -> pd.DataFrame:
    """Materialise ORM rows so the UI never touches detached instances."""
    if not tickets:
        return pd.DataFrame(columns=TICKET_COLUMNS)

    return pd.DataFrame([ticket_to_dict(ticket) for ticket in tickets])


# --------------------------------------------------------------------------- #
# Writes -- the caller commits
# --------------------------------------------------------------------------- #

def create_ticket(
    session,
    title,
    description,
    priority,
    category,
    created_by,
    assigned_to=None,
    status=STATUS_OPEN,
):
    now = _now()

    ticket = Ticket(
        title=title,
        description=description,
        status=status,
        priority=priority,
        category=category,
        created_by=created_by,
        assigned_to=assigned_to,
        created_at=now,
        modified_at=now,
        modified_by=created_by,
    )

    session.add(ticket)
    # Flush rather than commit: assigns the server-generated ticket_id so the
    # caller can report it, while leaving the transaction open.
    session.flush()

    return ticket


def add_message(session, ticket_id, author, message):
    now = _now()

    session.add(
        TicketMessage(
            ticket_id=ticket_id,
            author=author,
            message_text=message,
            created_at=now,
        )
    )

    ticket = session.get(Ticket, ticket_id)
    if ticket is not None:
        ticket.modified_at = now
        ticket.modified_by = author


def update_ticket(
    session,
    ticket_id,
    status,
    priority,
    assigned_to,
    modified_by,
    resolution_summary=None,
):
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        return None

    ticket.status = status
    ticket.priority = priority
    ticket.assigned_to = assigned_to
    ticket.modified_at = _now()
    ticket.modified_by = modified_by

    # Only overwrite when the caller actually passed something -- callers that
    # don't manage this field (e.g. a status-only update) shouldn't blank it.
    if resolution_summary is not None:
        ticket.resolution_summary = resolution_summary

    return ticket


def delete_ticket(session, ticket_id):
    ticket = session.get(Ticket, ticket_id)
    if ticket is None:
        return False

    # ticket_messages.ticket_id has ON DELETE CASCADE and the relationship is
    # mapped with passive_deletes=True, so this issues one DELETE on tickets and
    # lets Postgres remove the thread -- no need to load the messages first.
    session.delete(ticket)

    return True
