"""
deletion_engine.py — Drives Playwright to submit account deletion requests.

Exposes only pure-async functions; main.py calls asyncio.run() exactly once
and passes a shared BrowserContext here and to confirmation_watcher.

Behaviour per difficulty:
  "easy"      → navigate, click deletion button, screenshot, return status
  "medium" / "hard" → log "manual_required", skip
  "impossible"      → log "impossible", skip

SMS / OTP detection:
  If an input[type=tel] or phone/otp field is visible after the first click,
  the service is flagged as "sms_blocked".
"""

import asyncio
import re
from pathlib import Path

from playwright.async_api import BrowserContext, Page

from logger import log_result

SCREENSHOTS_DIR = Path("logs/screenshots")
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

# Text patterns matched against button / link / submit text (case-insensitive)
_DELETE_BUTTON_TEXTS = [
    "delete account",
    "delete my account",
    "close account",
    "deactivate",
    "remove account",
    "delete your account",
    "permanently delete",
    "terminate account",
    "cancel account",
]

# Selectors that betray an SMS / OTP challenge
_SMS_SELECTORS = [
    "input[type='tel']",
    "input[name*='phone']",
    "input[name*='mobile']",
    "input[name*='otp']",
    "input[name*='sms']",
    "input[placeholder*='phone' i]",
    "input[placeholder*='OTP']",
    "input[placeholder*='code' i]",
]

_PAGE_LOAD_WAIT_MS = 5_000
_POST_CLICK_WAIT_MS = 3_000
_BETWEEN_SERVICES_S = 10


async def _is_sms_blocked(page: Page) -> bool:
    """Return True if any SMS/OTP input is visible on the page."""
    for sel in _SMS_SELECTORS:
        try:
            if await page.locator(sel).first.is_visible(timeout=1_000):
                return True
        except Exception:
            pass
    return False


async def _find_and_click_delete_button(page: Page) -> bool:
    """
    Try each deletion text pattern against buttons/links on the page.
    Returns True if a matching element was clicked.
    """
    for text in _DELETE_BUTTON_TEXTS:
        pattern = re.compile(text, re.IGNORECASE)
        candidates = [
            page.get_by_role("button", name=pattern),
            page.get_by_role("link", name=pattern),
            page.locator(f"button:text-matches('{text}', 'i')"),
            page.locator(f"a:text-matches('{text}', 'i')"),
            page.locator(f"input[type='submit'][value*='{text}' i]"),
        ]
        for locator in candidates:
            try:
                if await locator.first.is_visible(timeout=1_500):
                    await locator.first.click()
                    return True
            except Exception:
                continue
    return False


async def process_service(
    context: BrowserContext,
    domain: str,
    entry: dict,
) -> str:
    """
    Attempt deletion for one service using the shared BrowserContext.

    Returns one of: "submitted" | "needs_manual" | "sms_blocked" |
                    "manual_required" | "impossible" | "failed"
    """
    service_name: str = entry.get("name", domain)
    url: str = entry.get("url", "")
    difficulty: str = entry.get("difficulty", "unknown").lower()

    if difficulty in ("medium", "hard"):
        log_result(service_name, domain, difficulty, "manual_required",
                   "Skipped — difficulty requires manual steps")
        return "manual_required"

    if difficulty == "impossible":
        log_result(service_name, domain, difficulty, "impossible",
                   "Service does not offer account deletion")
        return "impossible"

    # --- difficulty == "easy" ---
    page: Page = await context.new_page()
    status = "failed"

    try:
        print(f"\n  → [{service_name}] Navigating to {url}")
        await page.goto(url, timeout=30_000, wait_until="domcontentloaded")
        await page.wait_for_timeout(_PAGE_LOAD_WAIT_MS)

        clicked = await _find_and_click_delete_button(page)

        if not clicked:
            log_result(service_name, domain, difficulty, "needs_manual",
                       "Could not locate deletion button automatically")
            status = "needs_manual"
        else:
            await page.wait_for_timeout(_POST_CLICK_WAIT_MS)

            if await _is_sms_blocked(page):
                log_result(service_name, domain, difficulty, "sms_blocked",
                           "SMS / OTP verification required — human intervention needed")
                status = "sms_blocked"
            else:
                log_result(service_name, domain, difficulty, "submitted",
                           f"Deletion button clicked on {url}")
                status = "submitted"

        safe_name = re.sub(r"[^\w-]", "_", service_name)
        screenshot_path = SCREENSHOTS_DIR / f"{safe_name}.png"
        await page.screenshot(path=str(screenshot_path), full_page=True)
        print(f"     Screenshot → {screenshot_path}")

    except Exception as exc:
        log_result(service_name, domain, difficulty, "failed", str(exc))
        status = "failed"
        print(f"  [ERROR] {service_name}: {exc}")
    finally:
        await page.close()

    return status


async def run_deletions(
    context: BrowserContext,
    matched_services: list[tuple[str, dict]],
) -> dict[str, str]:
    """
    Attempt deletion for every service in matched_services.

    Args:
        context          : Shared Playwright BrowserContext (owned by main.py).
        matched_services : List of (domain, jdm_entry) pairs.

    Returns:
        dict mapping service_name → status string.
    """
    results: dict[str, str] = {}

    for idx, (domain, entry) in enumerate(matched_services):
        service_name = entry.get("name", domain)

        if idx > 0 and entry.get("difficulty", "").lower() == "easy":
            print(f"\n  ⏳  Waiting {_BETWEEN_SERVICES_S}s before next service …")
            await asyncio.sleep(_BETWEEN_SERVICES_S)

        status = await process_service(context, domain, entry)
        results[service_name] = status

    return results
