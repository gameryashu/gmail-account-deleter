"""
confirmation_watcher.py — Polls Gmail for confirmation / verification emails after
a deletion submission, then follows each qualifying link via Playwright.

Pure async — main.py passes its shared BrowserContext in.

Poll interval : 30 seconds
Max duration  : 10 minutes (20 polls) per service
"""

import asyncio
import base64
import re
import time
from pathlib import Path

from googleapiclient.discovery import Resource
from playwright.async_api import BrowserContext, Page

from logger import log_result

SCREENSHOTS_DIR = Path("logs/screenshots")
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

_GMAIL_QUERY = "subject:(confirm OR verify OR delete OR account) newer_than:1h"

_CONFIRM_KEYWORDS = frozenset(
    ["confirm", "verify", "delete", "unsubscribe", "cancel", "deactivate"]
)

_URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.IGNORECASE)

_POLL_INTERVAL_S = 30
_MAX_WAIT_S = 600
_LINK_WAIT_MS = 3_000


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


def _extract_confirm_urls(body: str) -> list[str]:
    """Return all URLs from body text that contain a confirmation keyword."""
    return [
        url
        for url in _URL_RE.findall(body)
        if any(kw in url.lower() for kw in _CONFIRM_KEYWORDS)
    ]


async def _follow_link(
    context: BrowserContext,
    url: str,
    service_name: str,
    link_idx: int,
) -> str:
    """Open a confirmation URL in a new tab, take a screenshot, close the tab."""
    page: Page = await context.new_page()
    status = "link_followed"
    try:
        await page.goto(url, timeout=30_000, wait_until="domcontentloaded")
        await page.wait_for_timeout(_LINK_WAIT_MS)

        safe_name = re.sub(r"[^\w-]", "_", service_name)
        screenshot_path = SCREENSHOTS_DIR / f"{safe_name}_confirm_{link_idx}.png"
        await page.screenshot(path=str(screenshot_path), full_page=True)
        print(f"     Confirmation link followed → {url}")
        print(f"     Screenshot → {screenshot_path}")
        status = "confirmed"
    except Exception as exc:
        print(f"  [WARN] Could not follow confirmation link {url}: {exc}")
        status = "link_followed"
    finally:
        await page.close()

    return status


async def watch_for_confirmation(
    service_name: str,
    gmail_service: Resource,
    context: BrowserContext,
) -> str:
    """
    Poll Gmail every 30 s for up to 10 minutes for confirmation emails.
    For each qualifying link found, open it in Playwright.

    Args:
        service_name  : Human-readable service name for logging.
        gmail_service : Authenticated Gmail API resource (sync SDK, called in thread).
        context       : Shared Playwright BrowserContext owned by main.py.

    Returns:
        "confirmed" | "link_followed" | "no_confirmation_found" | "watcher_error"
    """
    deadline = time.monotonic() + _MAX_WAIT_S
    already_seen: set[str] = set()
    link_idx = 0
    final_status = "no_confirmation_found"

    print(f"\n  👀  Watching for confirmation emails for [{service_name}] …")

    while time.monotonic() < deadline:
        # Run the blocking Gmail API call in a thread pool so the event loop stays alive
        try:
            resp = await asyncio.get_event_loop().run_in_executor(
                None,
                lambda: gmail_service.users()
                .messages()
                .list(userId="me", q=_GMAIL_QUERY, maxResults=20)
                .execute(),
            )
            messages: list[dict] = resp.get("messages", [])
        except Exception as exc:
            print(f"  [WARN] Gmail poll failed: {exc}")
            await asyncio.sleep(_POLL_INTERVAL_S)
            continue

        for msg_stub in messages:
            msg_id: str = msg_stub["id"]
            if msg_id in already_seen:
                continue
            already_seen.add(msg_id)

            try:
                msg = await asyncio.get_event_loop().run_in_executor(
                    None,
                    lambda mid=msg_id: gmail_service.users()
                    .messages()
                    .get(userId="me", id=mid, format="full")
                    .execute(),
                )
            except Exception as exc:
                print(f"  [WARN] Could not fetch message {msg_id}: {exc}")
                continue

            body = _decode_body(msg.get("payload", {}))
            confirm_urls = _extract_confirm_urls(body)

            for url in confirm_urls:
                link_idx += 1
                status = await _follow_link(context, url, service_name, link_idx)
                log_result(service_name, "", "", status,
                           f"Confirmation link: {url[:100]}")
                final_status = status

        if final_status in ("confirmed", "link_followed"):
            break

        remaining = int(deadline - time.monotonic())
        print(f"     No new links yet. {remaining}s remaining before timeout …")
        await asyncio.sleep(_POLL_INTERVAL_S)

    if final_status == "no_confirmation_found":
        print(f"  ℹ️  No confirmation email found for [{service_name}] within 10 min.")

    return final_status
