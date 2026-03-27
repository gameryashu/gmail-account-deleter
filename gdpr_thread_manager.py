"""
gdpr_thread_manager.py — Scans for replies to Right-to-Erasure requests and handles them.

1. Finds threads with "Right to Erasure Request".
2. Extracts the latest reply.
3. Classifies using Claude 3 Haiku into:
   needs_confirmation, needs_more_info, auto_responder, deleted.
4. If "needs_confirmation", automatically replies confirming the request.
"""

import os
import sys
import json
import base64
import re
import argparse
from email.message import EmailMessage

try:
    import requests
    _REQUESTS_AVAILABLE = True
except ImportError:
    _REQUESTS_AVAILABLE = False

from gmail_auth import get_service

# We can reuse the body decoder from confirmation_watcher if we want,
# but it's simple enough to copy/adapt here to avoid circular imports.
def _decode_body(payload: dict) -> str:
    """Recursively decode the first text/plain or text/html part of a message."""
    mime = payload.get("mimeType", "")

    if mime in ("text/plain", "text/html"):
        data = payload.get("body", {}).get("data", "")
        if data:
            return base64.urlsafe_b64decode(data + "==").decode("utf-8", errors="replace")

    for part in payload.get("parts", []):
        result = _decode_body(part)
        if result:
            return result

    return ""

_ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
_LLM_MODEL = "claude-3-haiku-20240307"

_SYSTEM_PROMPT = """\
You are an AI assistant managing GDPR/CCPA erasure request replies.
Read the body of the email reply from the privacy team.
Classify the reply into exactly one of the following four categories:
["needs_confirmation", "needs_more_info", "auto_responder", "deleted"]

- "needs_confirmation": Asking the user to manually confirm deletion (e.g. "Reply YES to confirm", "Are you sure?", "Please confirm").
- "needs_more_info": Asking for more details (e.g. account ID, ID proof, reason for deletion).
- "auto_responder": Automated receipt acknowledgment (e.g. "We received your email", "Ticket created").
- "deleted": Confirmation the account has been deleted (e.g. "Your account has been deleted", "Data erased").

Output ONLY a JSON object with a single key "category" containing your classification.
"""

_CONFIRMATION_REPLY_BODY = (
    "Hello,\n\n"
    "I confirm my request to permanently delete this account and all associated data. "
    "Please proceed immediately.\n\n"
    "Thank you."
)

def classify_reply(body_text: str) -> str:
    """Call Claude 3 Haiku to classify the email body."""
    if not _REQUESTS_AVAILABLE:
        print("  [WARN] requests module missing, returning 'needs_more_info' as fallback.")
        return "needs_more_info"

    if not _ANTHROPIC_API_KEY:
        print("  [WARN] ANTHROPIC_API_KEY missing, returning 'needs_more_info' as fallback.")
        return "needs_more_info"

    headers = {
        "x-api-key": _ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    payload = {
        "model": _LLM_MODEL,
        "max_tokens": 100,
        "system": _SYSTEM_PROMPT,
        "messages": [
            {
                "role": "user",
                "content": f"Here is the email reply to classify:\n\n{body_text[:3000]}"
            }
        ]
    }

    try:
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers=headers,
            json=payload,
            timeout=15,
        )
        resp.raise_for_status()
        raw_text = resp.json()["content"][0]["text"].strip()
        raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.S).strip()
        data = json.loads(raw_text)
        category = data.get("category", "needs_more_info")
        if category not in ["needs_confirmation", "needs_more_info", "auto_responder", "deleted"]:
            return "needs_more_info"
        return category
    except Exception as exc:
        print(f"  [ERROR] Classification failed: {exc}")
        return "needs_more_info"


def _send_reply(service, thread_id: str, in_reply_to: str, subject: str, to_addr: str) -> str:
    """Draft and send a reply message to the existing thread."""
    msg = EmailMessage()
    msg.set_content(_CONFIRMATION_REPLY_BODY)
    msg["To"] = to_addr
    # Ensure subject has Re:
    msg["Subject"] = subject if subject.lower().startswith("re:") else f"Re: {subject}"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to

    encoded_message = base64.urlsafe_b64encode(msg.as_bytes()).decode()

    create_message = {
        "raw": encoded_message,
        "threadId": thread_id
    }

    try:
        sent_msg = service.users().messages().send(userId="me", body=create_message).execute()
        return sent_msg["id"]
    except Exception as exc:
        print(f"  [ERROR] Failed to send reply: {exc}")
        return ""


def run(dry_run: bool = False, limit: int = None):
    print("\n" + "=" * 60)
    print("  GDPR THREAD MANAGER")
    print("=" * 60)

    service = get_service()

    # Find threads that we initiated with "Right to Erasure Request"
    # We look for threads that have replies (messages > 1 helps, but query might return based on subject alone)
    query = 'subject:("Right to Erasure Request")'
    print(f"Scanning inbox for threads matching subject: 'Right to Erasure Request' ...")
    
    try:
        response = service.users().threads().list(userId="me", q=query).execute()
    except Exception as exc:
        print(f"[FATAL] Failed to list threads: {exc}")
        sys.exit(1)

    threads = response.get("threads", [])
    if not threads:
        print("No Right to Erasure threads found.")
        return

    print(f"Found {len(threads)} potential threads.")
    
    threads_processed = 0

    for thread_stub in threads:
        if limit and threads_processed >= limit:
            break

        thread_id = thread_stub["id"]
        t_data = service.users().threads().get(userId="me", id=thread_id).execute()
        messages = t_data.get("messages", [])

        # If there's only 1 message, no one has replied yet.
        if len(messages) <= 1:
            continue

        threads_processed += 1
        
        # Analyze the latest message (which should be the reply)
        latest_msg = messages[-1]
        
        # Check if the latest message was sent by us. If so, we already replied.
        headers = latest_msg["payload"].get("headers", [])
        from_hdr = next((h["value"] for h in headers if h["name"].lower() == "from"), "")
        to_hdr = next((h["value"].split(",") for h in headers if h["name"].lower() == "to"), [])
        subject_hdr = next((h["value"] for h in headers if h["name"].lower() == "subject"), "")
        msg_id_hdr = next((h["value"] for h in headers if h["name"].lower() == "message-id"), "")

        # Get our own email address
        my_profile = service.users().getProfile(userId="me").execute()
        my_email = my_profile["emailAddress"]

        if my_email in from_hdr:
            print(f"[{threads_processed}] Thread '{subject_hdr[:40]}...' - We sent the last message. Skipping.")
            continue

        body_text = _decode_body(latest_msg.get("payload", {}))
        
        print(f"[{threads_processed}] Thread '{subject_hdr[:40]}...'")
        print(f"  → Analyzing reply from: {from_hdr}")
        
        category = classify_reply(body_text)
        print(f"  → Classification: {category}")

        if category == "needs_confirmation":
            if dry_run:
                print(f"  → [DRY-RUN] Would send confirmation reply to {from_hdr}.")
            else:
                print(f"  → Sending automated confirmation reply...")
                _send_reply(service, thread_id, msg_id_hdr, subject_hdr, from_hdr)
                print(f"  → Reply sent.")
        elif category == "auto_responder":
            print("  → Ignoring auto-responder.")
        elif category == "deleted":
            print("  → Account successfully deleted. No action needed.")
        else: # needs_more_info
            print("  → Needs manual review/more info. Skipping automated reply.")

if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Manage GDPR responses via Claude Haiku.")
    parser.add_argument("--dry-run", action="store_true", help="Do not send emails.")
    parser.add_argument("--limit", type=int, default=None, help="Limit number of threads processed.")
    args = parser.parse_args()
    
    run(dry_run=args.dry_run, limit=args.limit)
