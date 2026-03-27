"""
legal_erasure_engine.py — GDPR/CCPA Right-to-Erasure Draft Generator & Sender

Strategy
--------
For domains rated 'impossible' or 'medium'/'hard' in deletion_log.csv, many
have no usable deletion UI but still have legal obligations under GDPR
(Article 17) and CCPA (Section 1798.105).  This module:

  1. Reads all such domains from the CSV.
  2. Derives the canonical root domain for each sender subdomain.
  3. Resolves the most likely privacy/DPO contact email using a priority chain:
       a) A hand-coded known-good table for very common services.
       b) Standard patterns: privacy@, dpo@, legal@, gdpr@, contact@.
       c) Attempts to fetch <root>/privacy-policy via HTTP and scrape an email.
  4. Generates a properly formatted, GDPR/CCPA compliant erasure request body.
  5a. DEFAULT (safe):  Saves each request as a GMAIL DRAFT via the Gmail API.
  5b. WITH --send:     Sends each email immediately via the gmail.send scope.
  6. Logs the outcome (draft_queued / sent / no_contact_found / error) to CSV.

Safety note
-----------
Without --send, drafts are saved but never auto-sent.  Open Gmail → Drafts,
review, and send in batches at your own pace.  Sending too many identical
emails in a short period may trigger spam filters; spread sends over hours/days.

Usage
-----
  python legal_erasure_engine.py [options]

  --dry-run      Print what would happen without touching Gmail.
  --send         Auto-send emails immediately (requires gmail.send scope).
  --limit N      Process at most N domains (for testing).
  --from-name    Your real name for the email signature.
  --skip-scrape  Skip the HTTP privacy-policy scrape step (faster).
"""

from __future__ import annotations

import argparse
import base64
import csv
import re
import sys
import time
from datetime import datetime
from email.mime.text import MIMEText
from pathlib import Path
from typing import Iterator
from urllib.parse import urlparse

# ──────────────────────────────────────────────────────────────────────────────
# Optional dependency: requests (for scraping privacy pages)
# ──────────────────────────────────────────────────────────────────────────────
try:
    import requests

    _REQUESTS_AVAILABLE = True
except ImportError:
    _REQUESTS_AVAILABLE = False

from gmail_auth import get_service
from logger import log_result

# ──────────────────────────────────────────────────────────────────────────────
# Paths
# ──────────────────────────────────────────────────────────────────────────────
LOGS_DIR = Path("logs")
CSV_PATH = LOGS_DIR / "deletion_log.csv"
ERASURE_LOG_PATH = LOGS_DIR / "erasure_requests.csv"

ERASURE_LOG_HEADERS = [
    "timestamp",
    "domain",
    "root_domain",
    "privacy_email",
    "contact_source",
    "status",
    "gmail_draft_id",
    "notes",
]

# ──────────────────────────────────────────────────────────────────────────────
# Known-good privacy contacts for high-traffic services
# (root domain → privacy email)
# ──────────────────────────────────────────────────────────────────────────────
KNOWN_PRIVACY_CONTACTS: dict[str, str] = {
    # Big Tech
    "google.com": "support.google.com/accounts/troubleshooter/6357590",  # web form; flag as web-form
    "microsoft.com": "privacy@microsoft.com",
    "apple.com": "privacy@apple.com",
    "amazon.com": "privacy@amazon.com",
    "amazon.in": "privacy@amazon.in",
    "meta.com": "privacy@meta.com",
    "facebook.com": "privacy@meta.com",
    "instagram.com": "privacy@meta.com",
    "whatsapp.com": "privacy@whatsapp.com",
    "twitter.com": "privacy@twitter.com",
    "x.com": "privacy@twitter.com",
    "linkedin.com": "privacy@linkedin.com",
    "paypal.com": "privacy@paypal.com",
    "stripe.com": "privacy@stripe.com",
    # Developer / Cloud
    "github.com": "privacy@github.com",
    "gitlab.com": "privacy@gitlab.com",
    "vercel.com": "privacy@vercel.com",
    "netlify.com": "privacy@netlify.com",
    "supabase.com": "privacy@supabase.com",
    "heroku.com": "privacy@heroku.com",
    "replit.com": "privacy@replit.com",
    "gitpod.io": "privacy@gitpod.io",
    "render.com": "privacy@render.com",
    "openai.com": "privacy@openai.com",
    "anthropic.com": "privacy@anthropic.com",
    "huggingface.co": "privacy@huggingface.co",
    "groq.com": "privacy@groq.com",
    "snyk.io": "gdpr@snyk.io",
    # Productivity / SaaS
    "notion.so": "privacy@notion.so",
    "slack.com": "feedback@slack.com",
    "zoom.us": "privacy@zoom.us",
    "canva.com": "privacy@canva.com",
    "figma.com": "privacy@figma.com",
    "loom.com": "privacy@loom.com",
    "typeform.com": "dpo@typeform.com",
    "smallpdf.com": "privacy@smallpdf.com",
    "pdffiller.com": "privacy@pdffiller.com",
    "surveymonkey.com": "privacy@surveymonkey.com",
    "quora.com": "privacy@quora.com",
    "medium.com": "yourprivacy@medium.com",
    "substack.com": "privacy@substack.com",
    "mailchimp.com": "privacy@mailchimp.com",
    # Gaming
    "steampowered.com": "privacy@valvesoftware.com",
    "epicgames.com": "privacy@epicgames.com",
    "activision.com": "privacy@activision.com",
    "ubisoft.com": "privacy@ubisoft.com",
    "ea.com": "privacy@ea.com",
    "riotgames.com": "privacy@riotgames.com",
    "netmarble.net": "privacy@netmarble.com",
    "mihoyo.com": "dpo@mihoyo.com",
    # E-commerce / Payments
    "shopify.com": "privacy@shopify.com",
    "razorpay.com": "privacy@razorpay.com",
    "paytm.com": "grievance@paytm.com",
    "flipkart.com": "grievance.officer@flipkart.com",
    "snapdeal.com": "grievance@snapdeal.com",
    "nykaa.com": "privacy@nykaa.com",
    "meesho.com": "privacy@meesho.com",
    # Creative / Design
    "adobe.com": "privacy@adobe.com",
    "envato.com": "privacy@envato.com",
    "shutterstock.com": "privacy@shutterstock.com",
    "fiverr.com": "privacy@fiverr.com",
    "upwork.com": "privacy@upwork.com",
    # Education
    "coursera.org": "privacy@coursera.org",
    "udemy.com": "privacy@udemy.com",
    "duolingo.com": "privacy@duolingo.com",
    "edx.org": "privacy@edx.org",
    "khanacademy.org": "privacy@khanacademy.org",
    "geeksforgeeks.org": "privacy@geeksforgeeks.org",
    "chess.com": "privacy@chess.com",
    # Social / Content
    "reddit.com": "redditrequest@reddit.com",
    "discord.com": "privacy@discord.com",
    "spotify.com": "privacy@spotify.com",
    "netflix.com": "privacy@netflix.com",
    "youtube.com": "privacy@google.com",
    "twitch.tv": "privacy@twitch.tv",
    "pinterest.com": "privacy@pinterest.com",
    "snapchat.com": "privacy@snap.com",
    "tiktok.com": "privacy@tiktok.com",
    # Misc / Indian services
    "icicibank.com": "ho.privacy@icicibank.com",
    "hdfc.com": "privacy@hdfcbank.com",
    "sbicard.com": "privacy.officer@sbicard.com",
    "phonepe.com": "grievance@phonepe.com",
    "groww.in": "grievance@groww.in",
    "zerodha.com": "privacy@zerodha.com",
    "zomato.com": "privacy@zomato.com",
    "swiggy.in": "privacy@swiggy.in",
    "ola.com": "dpo@olacabs.com",
    "uber.com": "privacy@uber.com",
    "dominos.co.in": "helpdesk@dominos.in",
    "makemytrip.com": "dpo@makemytrip.com",
    "irctc.co.in": "grievances@irctc.co.in",
    "jio.com": "privacy@ril.com",
    "airtel.in": "airtelindiaprivacy@bharti.in",
}

# ──────────────────────────────────────────────────────────────────────────────
# Helper: derive root domain from sub-domain strings
# ──────────────────────────────────────────────────────────────────────────────

# Known second-level TLDs that should NOT be stripped further
_SECOND_LEVEL_TLDS = {
    "co.in", "co.uk", "com.au", "com.br", "com.cn", "org.in",
    "net.in", "gov.in", "ac.in", "edu.in", "nic.in",
}


def _root_domain(domain: str) -> str:
    """
    Return the registrable root domain for a given domain/subdomain string.

    Examples:
        email.coursera.org  →  coursera.org
        e.udemymail.com     →  udemymail.com   (transactional subdomain)
        notifications.wix.com → wix.com
        connect.aubank.in   →  aubank.in
    """
    # Strip leading dot / whitespace
    domain = domain.strip().lstrip(".")

    # If it already looks like a root with known TLD, return as-is
    parts = domain.split(".")

    # Handle second-level TLDs like co.in
    if len(parts) >= 3:
        two_part_tld = f"{parts[-2]}.{parts[-1]}"
        if two_part_tld in _SECOND_LEVEL_TLDS:
            # registrable = parts[-3] + "." + two_part_tld
            return f"{parts[-3]}.{two_part_tld}"

    # Otherwise registrable = last two parts
    if len(parts) >= 2:
        return f"{parts[-2]}.{parts[-1]}"

    return domain


# ──────────────────────────────────────────────────────────────────────────────
# Contact resolution
# ──────────────────────────────────────────────────────────────────────────────

_EMAIL_RE = re.compile(r"[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}")
_PRIVACY_KEYWORDS = re.compile(r"privacy|dpo|gdpr|legal|data.?protection", re.I)


def _scrape_privacy_email(root: str, timeout: int = 6) -> str | None:
    """
    Attempt to fetch <root>/privacy-policy and extract a privacy-related email.
    Returns the first match, or None on failure.
    """
    if not _REQUESTS_AVAILABLE:
        return None

    urls_to_try = [
        f"https://{root}/privacy-policy",
        f"https://{root}/privacy",
        f"https://www.{root}/privacy-policy",
        f"https://www.{root}/privacy",
    ]
    headers = {"User-Agent": "Mozilla/5.0 (compatible; PrivacyRequestBot/1.0)"}

    for url in urls_to_try:
        try:
            resp = requests.get(url, timeout=timeout, headers=headers, allow_redirects=True)
            if resp.status_code == 200:
                # Look for emails near privacy/dpo keywords
                text = resp.text
                # Try to find emails close to privacy-related text
                candidates: list[str] = []
                for match in _EMAIL_RE.finditer(text):
                    email = match.group(0).lower()
                    # Prefer emails at the root domain
                    if root.lower() in email:
                        candidates.append(email)
                    elif _PRIVACY_KEYWORDS.search(email):
                        candidates.append(email)

                if candidates:
                    return candidates[0]
        except Exception:
            continue

    return None


def resolve_privacy_contact(domain: str, *, skip_scrape: bool = False) -> tuple[str | None, str]:
    """
    Return (privacy_email, source_description) for a given domain.

    Priority:
      1. KNOWN_PRIVACY_CONTACTS table (exact root match)
      2. Standard guesses: privacy@, dpo@, gdpr@, legal@
      3. HTTP scrape of the privacy policy page  (skipped if skip_scrape=True)
      4. Returns (None, 'not_found') if all fail
    """
    root = _root_domain(domain)

    # 1. Known table
    if root in KNOWN_PRIVACY_CONTACTS:
        return KNOWN_PRIVACY_CONTACTS[root], "known_table"

    # 2. Standard pattern guesses (we just return the most likely; won't verify)
    standard_guesses = [
        f"privacy@{root}",
        f"dpo@{root}",
        f"gdpr@{root}",
        f"legal@{root}",
        f"contact@{root}",
    ]

    # 3. Attempt scrape
    if not skip_scrape:
        scraped = _scrape_privacy_email(root)
        if scraped:
            return scraped, "scraped_privacy_page"

    # Fall back to best guess (privacy@root) — will be in the draft, user can correct
    return standard_guesses[0], "pattern_guess_unverified"


# ──────────────────────────────────────────────────────────────────────────────
# Email body generation
# ──────────────────────────────────────────────────────────────────────────────

_ERASURE_TEMPLATE = """\
Subject: Formal Right to Erasure Request under GDPR Art. 17 / CCPA § 1798.105

To the Data Protection Officer / Privacy Team,

I am writing to formally exercise my right to erasure ("right to be forgotten")
as granted under Article 17 of the EU General Data Protection Regulation (GDPR)
and/or Section 1798.105 of the California Consumer Privacy Act (CCPA).

I request that you:

  1. Permanently delete all personal data you hold relating to the email address
     associated with my account: {user_email}

  2. Confirm in writing that:
     (a) all personal data has been erased,
     (b) all third parties to whom my data was disclosed have been notified, and
     (c) no further processing of my data will occur.

  3. If you cannot fulfil this request in full, please provide a written
     explanation of the legal basis under which you retain any portion of my
     data, citing the specific exemption relied upon (e.g., GDPR Art. 17(3)).

Under GDPR, you are required to respond without undue delay and within one
calendar month of receiving this request.  Under CCPA, you are required to
respond within 45 days.

Service / Domain: {root_domain}
Request date: {date}

I have not received a satisfactory automated deletion path via your website,
which is why I am submitting this formal legal request.

Please acknowledge receipt of this request.

Regards,
{full_name}
{user_email}

---
This email was generated to exercise statutory privacy rights. It is not
spam. If you believe this was sent in error, please disregard.
"""


def _build_erasure_email(
    *,
    from_name: str,
    from_email: str,
    to_email: str,
    root_domain: str,
) -> MIMEText:
    """Build the MIME message for the erasure request."""
    body = _ERASURE_TEMPLATE.format(
        user_email=from_email,
        root_domain=root_domain,
        date=datetime.utcnow().strftime("%Y-%m-%d"),
        full_name=from_name,
    )

    msg = MIMEText(body, "plain", "utf-8")
    msg["From"] = f"{from_name} <{from_email}>"
    msg["To"] = to_email
    msg["Subject"] = (
        f"Right to Erasure Request — {root_domain} "
        f"[{datetime.utcnow().strftime('%Y-%m-%d')}]"
    )
    return msg


# ──────────────────────────────────────────────────────────────────────────────
# CSV helpers
# ──────────────────────────────────────────────────────────────────────────────


def _iter_target_rows(csv_path: Path) -> Iterator[dict[str, str]]:
    """
    Yield rows from deletion_log.csv where status is 'impossible' or
    'manual_required' (which covers medium/hard entries).
    De-duplicates by root domain so we send exactly one email per company
    even if there are many transactional subdomains.
    """
    seen_roots: set[str] = set()
    with open(csv_path, newline="", encoding="utf-8") as f:
        reader = csv.DictReader(f)
        for row in reader:
            status = row.get("status", "").lower()
            if status not in ("impossible", "manual_required"):
                continue
            domain = row.get("domain", "").strip()
            if not domain:
                continue
            root = _root_domain(domain)
            if root in seen_roots:
                continue
            seen_roots.add(root)
            yield row


def _append_erasure_log(record: dict) -> None:
    """Append one row to the erasure_requests.csv tracking file."""
    new_file = not ERASURE_LOG_PATH.exists()
    with open(ERASURE_LOG_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=ERASURE_LOG_HEADERS, extrasaction="ignore")
        if new_file:
            writer.writeheader()
        writer.writerow(record)


# ──────────────────────────────────────────────────────────────────────────────
# Gmail draft creation + direct send
# ──────────────────────────────────────────────────────────────────────────────


def _create_draft(service, raw_mime: MIMEText) -> str:
    """
    Upload the MIME message as a Gmail Draft.
    Returns the new draft's ID.
    """
    encoded = base64.urlsafe_b64encode(raw_mime.as_bytes()).decode("utf-8")
    body = {"message": {"raw": encoded}}
    draft = service.users().drafts().create(userId="me", body=body).execute()
    return draft["id"]


def _send_message(service, raw_mime: MIMEText) -> str:
    """
    Send the MIME message immediately via the gmail.send scope.
    Returns the sent message's ID.

    Requires the gmail.send OAuth scope (included in gmail_auth.SCOPES).
    If the token was minted before that scope was added, delete token.json
    and re-run to trigger a fresh OAuth consent screen.
    """
    encoded = base64.urlsafe_b64encode(raw_mime.as_bytes()).decode("utf-8")
    body = {"raw": encoded}
    message = service.users().messages().send(userId="me", body=body).execute()
    return message["id"]


def _get_authenticated_user_email(service) -> str:
    """Return the email address of the authenticated Gmail account."""
    profile = service.users().getProfile(userId="me").execute()
    return profile["emailAddress"]


# ──────────────────────────────────────────────────────────────────────────────
# Main engine
# ──────────────────────────────────────────────────────────────────────────────


def run(
    *,
    dry_run: bool = False,
    auto_send: bool = False,
    limit: int | None = None,
    from_name: str,
    skip_scrape: bool = False,
) -> None:
    """
    Core execution loop.

    Parameters
    ----------
    dry_run     : if True, prints what would happen without touching Gmail.
    auto_send   : if True, send emails immediately (uses gmail.send scope).
                  Default False = save as Drafts only.
    limit       : cap on number of domains to process (for testing).
    from_name   : Your real full name for the email signature.
    skip_scrape : Skip HTTP scraping of privacy policy pages.
    """
    mode_label = "AUTO-SEND" if auto_send else "DRAFT GENERATOR"
    print("\n" + "=" * 70)
    print(f"  LEGAL ERASURE ENGINE — Right-to-Erasure {mode_label}")
    print("=" * 70)
    if auto_send:
        print("  ⚠️  --send is active: emails will be dispatched immediately.")
        print("     Tip: use --limit 5 for a first test run.\n")

    if not CSV_PATH.exists():
        print(f"[ERROR] Deletion log not found: {CSV_PATH}")
        sys.exit(1)

    # Authenticate and get Gmail service
    if not dry_run:
        print("[AUTH] Authenticating with Gmail API …")
        service = get_service()
        user_email = _get_authenticated_user_email(service)
        print(f"[AUTH] Authenticated as: {user_email}")
    else:
        service = None
        user_email = "you@example.com"
        print("[DRY-RUN] Gmail not connected — simulating only.")

    # Collect target rows
    all_targets = list(_iter_target_rows(CSV_PATH))
    if limit:
        all_targets = all_targets[:limit]

    total = len(all_targets)
    print(f"\n[INFO] Found {total} unique root domains to process.\n")

    counts = {"draft_queued": 0, "sent": 0, "no_contact_found": 0, "error": 0, "dry_run": 0}

    for i, row in enumerate(all_targets, 1):
        domain = row.get("domain", "").strip()
        service_name = row.get("service", domain)
        difficulty = row.get("difficulty", "unknown")
        root = _root_domain(domain)

        print(f"[{i:>3}/{total}] {root} ({service_name})  difficulty={difficulty}")

        # Resolve privacy contact
        privacy_email, contact_source = resolve_privacy_contact(
            domain, skip_scrape=skip_scrape
        )

        if not privacy_email:
            print(f"         → No contact found — skipping.")
            record = {
                "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z",
                "domain": domain,
                "root_domain": root,
                "privacy_email": "",
                "contact_source": "not_found",
                "status": "no_contact_found",
                "gmail_draft_id": "",
                "notes": "No privacy email could be determined",
            }
            _append_erasure_log(record)
            log_result(
                service=service_name,
                domain=domain,
                difficulty=difficulty,
                status="erasure_no_contact",
                notes="No privacy contact found",
            )
            counts["no_contact_found"] += 1
            continue

        print(f"         → Contact: {privacy_email}  (source: {contact_source})")

        # Build email
        mime_msg = _build_erasure_email(
            from_name=from_name,
            from_email=user_email,
            to_email=privacy_email,
            root_domain=root,
        )

        draft_id = ""
        status = ""
        notes = ""

        if dry_run:
            action_label = "send" if auto_send else "create draft"
            print(f"         → [DRY-RUN] Would {action_label} to {privacy_email}")
            status = "dry_run_skipped"
            counts["dry_run"] += 1
        else:
            try:
                if auto_send:
                    msg_id = _send_message(service, mime_msg)
                    print(f"         → ✉️  Sent immediately  (message_id={msg_id})")
                    status = "sent"
                    notes = f"Email sent via gmail.send; contact_source={contact_source}"
                    counts["sent"] += 1
                    draft_id = msg_id  # re-use field for the sent message ID
                    log_result(
                        service=service_name,
                        domain=domain,
                        difficulty=difficulty,
                        status="erasure_sent",
                        notes=f"GDPR/CCPA erasure email sent → {privacy_email}",
                    )
                else:
                    draft_id = _create_draft(service, mime_msg)
                    print(f"         → Draft created  (id={draft_id})")
                    status = "draft_queued"
                    notes = f"Draft saved to Gmail Drafts folder; contact_source={contact_source}"
                    counts["draft_queued"] += 1
                    log_result(
                        service=service_name,
                        domain=domain,
                        difficulty=difficulty,
                        status="erasure_draft_queued",
                        notes=f"GDPR/CCPA erasure draft created → {privacy_email}",
                    )

                # Rate-limit: Gmail API quota (100 sends/day on free tier)
                time.sleep(0.6 if auto_send else 0.4)

            except Exception as exc:
                print(f"         → [ERROR] {exc}")
                status = "error"
                notes = str(exc)
                counts["error"] += 1
                log_result(
                    service=service_name,
                    domain=domain,
                    difficulty=difficulty,
                    status="erasure_error",
                    notes=f"{'Send' if auto_send else 'Draft creation'} failed: {exc}",
                )

        record = {
            "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z",
            "domain": domain,
            "root_domain": root,
            "privacy_email": privacy_email,
            "contact_source": contact_source,
            "status": status,
            "gmail_draft_id": draft_id,
            "notes": notes,
        }
        _append_erasure_log(record)

    # ── Final summary ──────────────────────────────────────────────────────────
    print("\n" + "=" * 70)
    print("  ERASURE ENGINE — COMPLETE")
    print("=" * 70)
    if auto_send:
        print(f"  Emails sent        : {counts['sent']}")
    else:
        print(f"  Drafts created     : {counts['draft_queued']}")
    print(f"  No contact found   : {counts['no_contact_found']}")
    print(f"  Errors             : {counts['error']}")
    if dry_run:
        print(f"  Dry-run skipped    : {counts['dry_run']}")
    print(f"\n  Detailed log       : {ERASURE_LOG_PATH.resolve()}")
    print()
    if not dry_run and counts["draft_queued"] > 0:
        print(
            "  → Open Gmail → Drafts to review and send your erasure requests.\n"
            "     Tip: send in batches of ~20/day to avoid spam detection."
        )
    if not dry_run and counts["sent"] > 0:
        print(f"  → {counts['sent']} erasure request(s) dispatched. Expect responses within 30 days (GDPR).")
    print("=" * 70 + "\n")


# ──────────────────────────────────────────────────────────────────────────────
# CLI entry-point
# ──────────────────────────────────────────────────────────────────────────────


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Generate Gmail Drafts (or send) GDPR/CCPA Right-to-Erasure requests.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print actions without touching Gmail.",
    )
    parser.add_argument(
        "--send",
        action="store_true",
        dest="auto_send",
        help=(
            "Send emails immediately via gmail.send scope instead of saving as Drafts. "
            "Use --limit for a small test batch first."
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Process at most N unique domains (for testing).",
    )
    parser.add_argument(
        "--from-name",
        type=str,
        default=None,
        metavar="NAME",
        help="Your full name for the email signature.",
    )
    parser.add_argument(
        "--skip-scrape",
        action="store_true",
        help="Skip HTTP privacy-policy scraping (faster, less thorough).",
    )
    return parser.parse_args()


if __name__ == "__main__":
    args = _parse_args()

    from_name = args.from_name
    if not from_name:
        from_name = input("Enter your full name for the erasure requests: ").strip()
        if not from_name:
            print("[ERROR] A name is required for the email signature.")
            sys.exit(1)

    run(
        dry_run=args.dry_run,
        auto_send=args.auto_send,
        limit=args.limit,
        from_name=from_name,
        skip_scrape=args.skip_scrape,
    )
