"""
gmail_auth.py — OAuth2 authentication for Gmail API.

Scopes:
  - gmail.readonly     (scan inbox)
  - gmail.modify       (mark confirmation emails as read)
  - gmail.compose      (create draft erasure-request emails)
  - gmail.send         (send erasure emails directly when --send flag is passed)

First run: opens browser for user consent and saves token.json.
Subsequent runs: loads and refreshes token from token.json.

NOTE: Both gmail.compose and gmail.send are included so the erasure engine
can operate in either draft-only mode (default, safe) or auto-send mode
(activated with --send flag). Drafts are always recommended first.
"""

from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build, Resource

SCOPES = [
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.modify",
    # compose = create/manage drafts
    "https://www.googleapis.com/auth/gmail.compose",
    # send = directly send messages (used by --send flag in legal_erasure_engine)
    "https://www.googleapis.com/auth/gmail.send",
]

CREDENTIALS_FILE = Path("credentials.json")
TOKEN_FILE = Path("token.json")


def get_service() -> Resource:
    """
    Return an authenticated Gmail API service object.

    Raises:
        FileNotFoundError: if credentials.json is missing.
        google.auth.exceptions.RefreshError: if token refresh fails.
    """
    if not CREDENTIALS_FILE.exists():
        raise FileNotFoundError(
            f"'{CREDENTIALS_FILE}' not found. "
            "Download it from Google Cloud Console → APIs & Services → Credentials."
        )

    creds: Credentials | None = None

    # Load existing token if it exists
    if TOKEN_FILE.exists():
        creds = Credentials.from_authorized_user_file(str(TOKEN_FILE), SCOPES)

    # Refresh or re-run OAuth flow
    if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            creds.refresh(Request())
        else:
            flow = InstalledAppFlow.from_client_secrets_file(
                str(CREDENTIALS_FILE), SCOPES
            )
            creds = flow.run_local_server(port=0)

        # Persist the token so next run is instant
        with open(TOKEN_FILE, "w", encoding="utf-8") as token_fp:
            token_fp.write(creds.to_json())

    service: Resource = build("gmail", "v1", credentials=creds)
    return service
