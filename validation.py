"""Form input validation and friendly DB-error messages for the Streamlit UI.

Pure functions -- no Streamlit or session dependency -- so every form in app.py
can call them without importing anything DB-related just to validate input.
"""

from __future__ import annotations

from sqlalchemy.exc import DataError, IntegrityError, OperationalError, SQLAlchemyError

# Keep these in sync with the column widths in models.py.
TITLE_MAX = 200
DESCRIPTION_MAX = 4000
MESSAGE_MAX = 4000
RESOLUTION_MAX = 4000
CATEGORY_MAX = 50  # Ticket.category -> String(50)
ASSIGNED_TO_MAX = 100  # Ticket.assigned_to -> String(100)


def validate_new_ticket(
    title: str, description: str, category: str | None, assigned_to: str
) -> list[str]:
    errors = []
    title = title.strip()
    if not title:
        errors.append("A title is required.")
    elif len(title) > TITLE_MAX:
        errors.append(f"Title must be {TITLE_MAX} characters or fewer (currently {len(title)}).")

    if len(description.strip()) > DESCRIPTION_MAX:
        errors.append(f"Description must be {DESCRIPTION_MAX} characters or fewer.")

    if category and len(category.strip()) > CATEGORY_MAX:
        errors.append(f"Category must be {CATEGORY_MAX} characters or fewer.")

    if assigned_to and len(assigned_to.strip()) > ASSIGNED_TO_MAX:
        errors.append(f"Assigned-to must be {ASSIGNED_TO_MAX} characters or fewer.")

    return errors


def validate_new_message(text: str) -> list[str]:
    errors = []
    text = text.strip()
    if not text:
        errors.append("Message cannot be empty.")
    elif len(text) > MESSAGE_MAX:
        errors.append(f"Message must be {MESSAGE_MAX} characters or fewer (currently {len(text)}).")
    return errors


def validate_ticket_update(assigned_to: str, resolution_summary: str) -> list[str]:
    errors = []
    if assigned_to and len(assigned_to.strip()) > ASSIGNED_TO_MAX:
        errors.append(f"Assigned-to must be {ASSIGNED_TO_MAX} characters or fewer.")
    if len(resolution_summary.strip()) > RESOLUTION_MAX:
        errors.append(f"Resolution summary must be {RESOLUTION_MAX} characters or fewer.")
    return errors


def friendly_db_error(error: SQLAlchemyError, action: str) -> str:
    """Translate a raised SQLAlchemyError into a message safe to show a user.

    ``action`` is a short present-tense phrase, e.g. "create the ticket".
    """
    if isinstance(error, DataError):
        return (
            f"Could not {action}: one of the fields is too long or in an "
            "unexpected format. Please shorten it and try again."
        )
    if isinstance(error, IntegrityError):
        return (
            f"Could not {action}: that change conflicts with an existing "
            "record or is missing required information."
        )
    if isinstance(error, OperationalError):
        return (
            f"Could not {action}: the database is temporarily unreachable. "
            "Please try again in a moment."
        )
    return f"Could not {action}: an unexpected database error occurred."
