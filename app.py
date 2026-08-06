"""Support ticket dashboard -- Streamlit on Databricks Apps, backed by Lakebase."""

from __future__ import annotations

import os

import streamlit as st
from sqlalchemy.exc import SQLAlchemyError

import crud
import validation
from db import session_scope

REFRESH_SECONDS = 30

st.set_page_config(
    page_title="Support Tickets",
    page_icon=":ticket:",
    layout="wide",
)

STATUS_COLORS = {
    crud.STATUS_OPEN: "orange",
    crud.STATUS_IN_PROGRESS: "blue",
    crud.STATUS_RESOLVED: "green",
    crud.STATUS_CLOSED: "gray",
}
PRIORITY_COLORS = {
    "Low": "gray",
    "Medium": "blue",
    "High": "orange",
    crud.PRIORITY_CRITICAL: "red",
}
STATUS_ICONS = {
    crud.STATUS_OPEN: "\U0001f7e0",
    crud.STATUS_IN_PROGRESS: "\U0001f535",
    crud.STATUS_RESOLVED: "\U0001f7e2",
    crud.STATUS_CLOSED: "⚪",
}
PRIORITY_ICONS = {
    "Low": "⚪",
    "Medium": "\U0001f535",
    "High": "\U0001f7e0",
    crud.PRIORITY_CRITICAL: "\U0001f534",
}


# --------------------------------------------------------------------------- #
# Identity
# --------------------------------------------------------------------------- #

def current_user() -> str:
    """Who is acting.

    Databricks Apps terminates auth at its proxy and forwards the signed-in
    identity as a request header, so the user never has to type their own name.
    Locally there is no proxy, hence the fallbacks.
    """
    try:
        headers = st.context.headers or {}
    except Exception:
        headers = {}

    for header in (
        "X-Forwarded-Email",
        "X-Forwarded-Preferred-Username",
        "X-Forwarded-User",
    ):
        value = headers.get(header)
        if value:
            return value

    return os.environ.get("DATABRICKS_USER") or "local-user"


# --------------------------------------------------------------------------- #
# Formatting helpers
# --------------------------------------------------------------------------- #

def format_timestamp(value) -> str:
    if value is None:
        return "--"
    return value.strftime("%Y-%m-%d %H:%M")


def option_index(options: list, value, default: int = 0) -> int:
    """Index of ``value`` in ``options``, tolerating values not in the list."""
    try:
        return options.index(value)
    except ValueError:
        return default


def merged_options(known: list[str], live: list[str]) -> list[str]:
    """Our vocabulary plus anything the existing rows actually use."""
    return known + [value for value in live if value not in known]


# --------------------------------------------------------------------------- #
# Data loading
# --------------------------------------------------------------------------- #

def load_filter_options() -> dict:
    with session_scope() as session:
        return {
            "status": crud.distinct_values(session, "status"),
            "priority": crud.distinct_values(session, "priority"),
            "category": crud.distinct_values(session, "category"),
            "assigned_to": crud.distinct_values(session, "assigned_to"),
        }


# --------------------------------------------------------------------------- #
# Sidebar
# --------------------------------------------------------------------------- #

def render_sidebar(options: dict) -> tuple[dict, bool]:
    with st.sidebar:
        st.header("🔎 Filters")

        filters = {
            "status": st.multiselect("Status", options["status"]),
            "priority": st.multiselect("Priority", options["priority"]),
            "category": st.multiselect("Category", options["category"]),
            "assigned_to": st.multiselect("Assigned to", options["assigned_to"]),
            "search": st.text_input(
                "Search",
                placeholder="Title or description",
            ).strip(),
        }

        st.divider()

        auto_refresh = st.toggle(
            f"Auto-refresh every {REFRESH_SECONDS}s",
            value=False,
            help="Reloads the metrics and ticket list without a full page rerun.",
        )

        if st.button("Refresh now", use_container_width=True):
            st.rerun()

    return filters, auto_refresh


# --------------------------------------------------------------------------- #
# Dashboard sections
# --------------------------------------------------------------------------- #

def render_metrics(metrics: dict) -> None:
    columns = st.columns(5)

    columns[0].metric("📋 Total", metrics["total"])
    columns[1].metric("🟠 Open", metrics["open"])
    columns[2].metric("🔵 In progress", metrics["progress"])
    columns[3].metric("🟢 Resolved", metrics["resolved"])
    columns[4].metric("🔴 Critical", metrics["critical"])

    # Surface statuses the constants in crud.py don't account for, rather than
    # letting them vanish between "Total" and the named counters.
    unmapped = {
        status: count
        for status, count in metrics["by_status"].items()
        if status not in (crud.STATUS_OPEN, crud.STATUS_IN_PROGRESS, crud.STATUS_RESOLVED)
    }

    if unmapped:
        summary = ", ".join(f"{status}: {count}" for status, count in sorted(unmapped.items()))
        st.caption(f"Other statuses -- {summary}")


def render_ticket_table(dataframe) -> int | None:
    """Ticket list; returns the selected ticket id, if any."""
    st.subheader(f"🗂️ Tickets ({len(dataframe)})")

    if dataframe.empty:
        st.info("No tickets match the current filters.")
        return None

    display = dataframe.drop(columns=["description"], errors="ignore").copy()
    display["status"] = display["status"].map(
        lambda v: f"{STATUS_ICONS.get(v, '⚪')} {v}" if v else v
    )
    display["priority"] = display["priority"].map(
        lambda v: f"{PRIORITY_ICONS.get(v, '⚪')} {v}" if v else v
    )

    event = st.dataframe(
        display,
        hide_index=True,
        use_container_width=True,
        on_select="rerun",
        selection_mode="single-row",
        # Bumping the generation gives the widget a new key, which is the
        # supported way to clear a stale row selection (row selections are
        # positional, so after a delete the old index points at another ticket).
        key=f"ticket_table_{st.session_state.get('table_generation', 0)}",
        column_config={
            "ticket_id": st.column_config.NumberColumn("ID", format="%d", width="small"),
            "title": st.column_config.TextColumn("Title", width="large"),
            "status": st.column_config.TextColumn("Status", width="small"),
            "priority": st.column_config.TextColumn("Priority", width="small"),
            "category": st.column_config.TextColumn("Category", width="small"),
            "created_by": st.column_config.TextColumn("Created by"),
            "assigned_to": st.column_config.TextColumn("Assigned to"),
            "created_at": st.column_config.DatetimeColumn(
                "Created", format="YYYY-MM-DD HH:mm"
            ),
            "modified_at": st.column_config.DatetimeColumn(
                "Modified", format="YYYY-MM-DD HH:mm"
            ),
            "modified_by": st.column_config.TextColumn("Modified by"),
        },
    )

    rows = event.selection.rows
    if not rows:
        st.caption("Select a row to open the ticket.")
        return None

    return int(dataframe.iloc[rows[0]]["ticket_id"])


def render_messages(messages: list[dict]) -> None:
    st.markdown("#### 💬 Conversation")

    if not messages:
        st.caption("No messages yet.")
        return

    for message in messages:
        with st.container(border=True):
            st.caption(
                f"**{message['author'] or 'unknown'}** -- "
                f"{format_timestamp(message['created_at'])}"
            )
            st.write(message["message_text"])


def render_message_form(ticket_id: int, user: str) -> None:
    with st.form(f"add_message_{ticket_id}", clear_on_submit=True):
        text = st.text_area("Add a message", height=110)
        submitted = st.form_submit_button("Post message", type="primary")

    if not submitted:
        return

    errors = validation.validate_new_message(text)
    if errors:
        st.warning("\n\n".join(errors))
        return

    try:
        with session_scope() as session:
            crud.add_message(session, ticket_id, user, text.strip())
    except SQLAlchemyError as error:
        st.error(validation.friendly_db_error(error, "post the message"))
        return

    st.toast("Message posted.")
    st.rerun(scope="fragment")


def render_update_form(ticket: dict, user: str, options: dict) -> None:
    status_options = merged_options(crud.STATUSES, options["status"])
    priority_options = merged_options(crud.PRIORITIES, options["priority"])

    with st.form(f"update_ticket_{ticket['ticket_id']}"):
        left, middle, right = st.columns(3)

        status = left.selectbox(
            "Status",
            status_options,
            index=option_index(status_options, ticket["status"]),
        )
        priority = middle.selectbox(
            "Priority",
            priority_options,
            index=option_index(priority_options, ticket["priority"]),
        )
        assigned_to = right.text_input(
            "Assigned to",
            value=ticket["assigned_to"] or "",
        )

        resolution_summary = st.text_area(
            "Resolution summary",
            value=ticket["resolution_summary"] or "",
            height=90,
        )

        submitted = st.form_submit_button("Save changes", type="primary")

    if not submitted:
        return

    errors = validation.validate_ticket_update(assigned_to, resolution_summary)
    if errors:
        st.warning("\n\n".join(errors))
        return

    try:
        with session_scope() as session:
            crud.update_ticket(
                session,
                ticket["ticket_id"],
                status=status,
                priority=priority,
                assigned_to=assigned_to.strip() or None,
                modified_by=user,
                # This form always manages the field, so an intentional clear
                # must reach crud as "" -- update_ticket treats None as "leave
                # untouched", which is for callers that don't show this field.
                resolution_summary=resolution_summary.strip(),
            )
    except SQLAlchemyError as error:
        st.error(validation.friendly_db_error(error, "update the ticket"))
        return

    st.toast("Ticket updated.")
    st.rerun(scope="fragment")


@st.dialog("Delete ticket")
def _confirm_delete_dialog(ticket_id: int, title: str) -> None:
    st.warning(
        f"Delete ticket **#{ticket_id} -- {title}**? This removes the ticket "
        "and its entire message thread. This cannot be undone."
    )

    confirmed = st.checkbox(
        f"Yes, permanently delete ticket #{ticket_id}",
        key=f"confirm_delete_{ticket_id}",
    )

    col_cancel, col_delete = st.columns(2)

    if col_cancel.button("Cancel", use_container_width=True):
        st.rerun()

    if col_delete.button(
        "Delete permanently",
        type="primary",
        disabled=not confirmed,
        use_container_width=True,
    ):
        try:
            with session_scope() as session:
                crud.delete_ticket(session, ticket_id)
        except SQLAlchemyError as error:
            st.error(validation.friendly_db_error(error, "delete the ticket"))
            return

        # Clear the table selection so the detail panel doesn't try to render
        # a ticket that no longer exists.
        st.session_state["table_generation"] = (
            st.session_state.get("table_generation", 0) + 1
        )
        st.toast(f"Ticket #{ticket_id} deleted.")
        st.rerun()


def render_delete_control(ticket: dict) -> None:
    if st.button(
        "🗑️ Delete ticket",
        key=f"delete_trigger_{ticket['ticket_id']}",
        use_container_width=True,
    ):
        _confirm_delete_dialog(ticket["ticket_id"], ticket["title"])


def render_detail(ticket_id: int, user: str, options: dict) -> None:
    with session_scope() as session:
        record = crud.get_ticket(session, ticket_id)

        if record is None:
            st.warning("That ticket no longer exists.")
            return

        ticket = crud.ticket_to_dict(record)
        messages = [
            crud.message_to_dict(message)
            for message in crud.get_messages(session, ticket_id)
        ]

    st.subheader(f"#{ticket['ticket_id']} -- {ticket['title']}")

    header = st.columns(4)

    header[0].markdown("**Status**")
    if ticket["status"]:
        header[0].badge(ticket["status"], color=STATUS_COLORS.get(ticket["status"], "gray"))
    else:
        header[0].write("--")

    header[1].markdown("**Priority**")
    if ticket["priority"]:
        header[1].badge(ticket["priority"], color=PRIORITY_COLORS.get(ticket["priority"], "gray"))
    else:
        header[1].write("--")

    header[2].markdown(f"**Category**\n\n{ticket['category'] or '--'}")
    header[3].markdown(f"**Assigned to**\n\n{ticket['assigned_to'] or 'unassigned'}")

    st.caption(
        f"Created by {ticket['created_by'] or 'unknown'} on "
        f"{format_timestamp(ticket['created_at'])} -- "
        f"last modified by {ticket['modified_by'] or 'unknown'} on "
        f"{format_timestamp(ticket['modified_at'])}"
    )

    if ticket["description"]:
        st.markdown("#### 📝 Description")
        st.write(ticket["description"])

    if ticket["resolution_summary"]:
        st.markdown("#### ✅ Resolution summary")
        st.write(ticket["resolution_summary"])

    left, right = st.columns([3, 2])

    with left:
        render_messages(messages)
        render_message_form(ticket["ticket_id"], user)

    with right:
        st.markdown("#### 🛠️ Update")
        render_update_form(ticket, user, options)
        render_delete_control(ticket)


def render_dashboard(filters: dict, user: str, options: dict) -> None:
    try:
        with session_scope() as session:
            metrics = crud.get_metrics(session)
            tickets = crud.get_tickets(session, **filters)
            dataframe = crud.tickets_to_dataframe(tickets)
    except SQLAlchemyError as error:
        st.error(validation.friendly_db_error(error, "load the tickets"))
        return

    render_metrics(metrics)
    st.divider()

    selected_id = render_ticket_table(dataframe)

    if selected_id is not None:
        st.divider()
        render_detail(selected_id, user, options)


# --------------------------------------------------------------------------- #
# New ticket
# --------------------------------------------------------------------------- #

def render_new_ticket(user: str, options: dict) -> None:
    created_id = st.session_state.pop("new_ticket_id", None)
    if created_id is not None:
        st.success(f"Created ticket #{created_id}.")

    priority_options = merged_options(crud.PRIORITIES, options["priority"])

    with st.form("create_ticket", clear_on_submit=True):
        title = st.text_input("Title")
        description = st.text_area("Description", height=160)

        left, middle, right = st.columns(3)

        priority = left.selectbox(
            "Priority",
            priority_options,
            index=option_index(priority_options, "Medium", default=0),
        )
        category = middle.selectbox(
            "Category",
            options["category"],
            index=None,
            placeholder="Pick or type a new one",
            accept_new_options=True,
        )
        assigned_to = right.text_input("Assign to", placeholder="Optional")

        submitted = st.form_submit_button("Create ticket", type="primary")

    if not submitted:
        return

    errors = validation.validate_new_ticket(title, description, category, assigned_to)
    if errors:
        st.warning("\n\n".join(errors))
        return

    category = (category or "").strip() or None

    try:
        with session_scope() as session:
            ticket = crud.create_ticket(
                session,
                title=title.strip(),
                description=description.strip(),
                priority=priority,
                category=category,
                created_by=user,
                assigned_to=assigned_to.strip() or None,
            )
            new_id = ticket.ticket_id
    except SQLAlchemyError as error:
        st.error(validation.friendly_db_error(error, "create the ticket"))
        return

    st.session_state["new_ticket_id"] = new_id
    st.rerun()


# --------------------------------------------------------------------------- #
# Page
# --------------------------------------------------------------------------- #

user = current_user()

st.title("🎫 Support Tickets")
st.caption(f"Signed in as {user}")

try:
    filter_options = load_filter_options()
except SQLAlchemyError as error:
    st.error(validation.friendly_db_error(error, "reach the database"))
    st.stop()
except RuntimeError as error:
    # Raised by db.py when the connection environment is not configured.
    st.error(str(error))
    st.stop()

active_filters, auto_refresh = render_sidebar(filter_options)

# run_every is read at decoration time, and the script re-runs top to bottom, so
# toggling auto-refresh in the sidebar re-decorates the fragment on the next run.
run_every = f"{REFRESH_SECONDS}s" if auto_refresh else None


@st.fragment(run_every=run_every)
def dashboard_fragment() -> None:
    render_dashboard(active_filters, user, filter_options)


tab_dashboard, tab_new = st.tabs(["📊 Dashboard", "➕ New ticket"])

with tab_dashboard:
    dashboard_fragment()

with tab_new:
    render_new_ticket(user, filter_options)
