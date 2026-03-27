"""
gmail_scanner.py — Scans the entire Gmail inbox and returns unique sender domains.

Handles Gmail's pagination via nextPageToken to ensure all messages are covered.
Google-owned domains are filtered out so they are never submitted to JustDeleteMe.
"""

import re
from typing import Generator

from googleapiclient.discovery import Resource

# Domains we own / never want to delete
_SKIP_DOMAINS: frozenset[str] = frozenset(
    {
        "gmail.com",
        "google.com",
        "googlemail.com",
        "youtube.com",
        "accounts.google.com",
        "mail.google.com",
        "no-reply.accounts.google.com",
    }
)

# Matches: "Display Name <user@domain.tld>"  OR bare "user@domain.tld"
_EMAIL_RE = re.compile(r"<([^>]+@([^>]+))>|[\w.+-]+@([\w.-]+\.[a-z]{2,})", re.IGNORECASE)


def _extract_domain(from_header: str) -> str | None:
    """Pull the sending domain from a raw From: header string."""
    m = _EMAIL_RE.search(from_header)
    if not m:
        return None
    # Group 2 is from the angle-bracket form; group 3 is from the bare form
    domain = (m.group(2) or m.group(3) or "").strip().lower()
    return domain if domain else None


def _iter_all_messages(service: Resource) -> Generator[dict, None, None]:
    """
    Yield every message stub in the inbox, following nextPageToken pagination.
    Each yielded object has at minimum {"id": "...", "threadId": "..."}.
    """
    page_token: str | None = None
    while True:
        kwargs: dict = {
            "userId": "me",
            "labelIds": ["INBOX"],
            "maxResults": 500,  # max allowed by Gmail API
        }
        if page_token:
            kwargs["pageToken"] = page_token

        response = service.users().messages().list(**kwargs).execute()
        messages: list[dict] = response.get("messages", [])
        yield from messages

        page_token = response.get("nextPageToken")
        if not page_token:
            break


def get_sender_domains(service: Resource) -> list[str]:
    """
    Scan the entire inbox and return a deduplicated, filtered list of sender domains.

    Args:
        service: Authenticated Gmail API resource from gmail_auth.get_service().

    Returns:
        Sorted list of unique sender domains (e.g. ["spotify.com", "twitter.com"]).
    """
    seen: set[str] = set()
    domains: list[str] = []

    total = 0
    print("Scanning Gmail inbox — this may take a while for large inboxes …")

    for msg_stub in _iter_all_messages(service):
        total += 1
        if total % 200 == 0:
            print(f"  … scanned {total} messages so far")

        try:
            # Only fetch the 'From' header, not the full payload
            msg = (
                service.users()
                .messages()
                .get(
                    userId="me",
                    id=msg_stub["id"],
                    format="metadata",
                    metadataHeaders=["From"],
                )
                .execute()
            )
        except Exception as exc:
            print(f"  [WARN] Could not fetch message {msg_stub['id']}: {exc}")
            continue

        headers: list[dict] = msg.get("payload", {}).get("headers", [])
        from_value: str = next(
            (h["value"] for h in headers if h.get("name", "").lower() == "from"),
            "",
        )

        domain = _extract_domain(from_value)
        if not domain:
            continue
        if domain in _SKIP_DOMAINS:
            continue
        if domain in seen:
            continue

        seen.add(domain)
        domains.append(domain)

    print(f"Scan complete. {total} messages scanned → {len(domains)} unique sender domains.")
    return sorted(domains)
