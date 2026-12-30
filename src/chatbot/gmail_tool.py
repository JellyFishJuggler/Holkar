import os
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool

from chatbot.database import sessionMaker
from chatbot.model import User

# Returned (instead of a human reply) when the user has not connected Gmail.
# _ToolEventHandler converts it to the SSE event {"type": "connect_gmail", ...}.
GMAIL_CONNECT_URL = "/auth/gmail/connect"
GMAIL_CONNECT_SENTINEL = f"CONNECT_GMAIL:{GMAIL_CONNECT_URL}"

@tool
def search_gmail_emails(
    query: str = "interview OR application OR offer OR recruiter",
    max_results: int = 5,
    config: RunnableConfig = None,
) -> str:
    """Use this tool to search for emails in Gmail based on a query. Returns a summary of the emails found."""
    user_id = (config or {}).get("configurable", {}).get("user_id")
    if not user_id:
        return GMAIL_CONNECT_SENTINEL

    db = sessionMaker()
    try:
        # configurable user_id is the username (see api.get_current_user)
        user = db.query(User).filter(User.username == str(user_id)).first()
        token = user.gmail_refresh_token if user else None
    finally:
        db.close()

    if not token:
        return GMAIL_CONNECT_SENTINEL

    creds = Credentials(
        token=None,
        refresh_token=token,
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.getenv("GOOGLE_CLIENT_ID"),
        client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
    )
    service = build("gmail", "v1", credentials=creds)

    msgs = (
        service.users()
        .messages()
        .list(userId="me", q=query, maxResults=min(max_results, 10))
        .execute()
        .get("messages", [])
    )
    if not msgs:
        return f"'{query}' ke liye koi email nahi mila."

    output = []
    for m in msgs:
        d = service.users().messages().get(userId="me", id=m["id"], format="metadata").execute()
        headers = {h["name"]: h["value"] for h in d["payload"]["headers"]}
        output.append(
            f"From: {headers.get('From', '')}\n"
            f"Date: {headers.get('Date', '')}\n"
            f"Subject: {headers.get('Subject', '')}\n"
            f"Snippet: {d.get('snippet', '')}"
        )

    return "\n\n---\n\n".join(output)