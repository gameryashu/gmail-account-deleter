"""
deletion_engine.py — Drives Playwright to submit account deletion requests.

Exposes only pure-async functions; main.py calls asyncio.run() exactly once
and passes a shared BrowserContext here and to confirmation_watcher.

Behaviour per difficulty:
  "easy"            → DOM text-matching deletion button, screenshot, return status
  "medium" / "hard" → Vision Agent: screenshot → Claude API → click/navigate
  "impossible"      → log "impossible", skip (handled by legal_erasure_engine)

Vision Agent (medium / hard):
  1. Playwright navigates to the service URL.
  2. Takes a full-page screenshot.
  3. Sends base64 image to Claude claude-sonnet-4-5 with a structured prompt.
  4. Claude returns one of:
       { "action": "click_selector", "value": "CSS_SELECTOR" }
       { "action": "click_coords",   "value": [x, y] }
       { "action": "navigate",       "value": "URL" }
       { "action": "not_found" }
  5. Playwright executes the action and takes a confirmation screenshot.
  6. Strict retry/API-call caps prevent runaway credit burn.

Environment variables (set in .env or shell):
  ANTHROPIC_API_KEY   — required for vision agent
  VISION_MAX_RETRIES  — max Claude calls per service (default: 3)
  VISION_MAX_TOTAL    — max total Claude calls across entire run (default: 50)

SMS / OTP detection:
  If an input[type=tel] or phone/otp field is visible after the first click,
  the service is flagged as "sms_blocked".
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import re
from pathlib import Path

from playwright.async_api import BrowserContext, Page

from logger import log_result

# ---------------------------------------------------------------------------
# Optional: load .env for ANTHROPIC_API_KEY
# ---------------------------------------------------------------------------
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

SCREENSHOTS_DIR = Path("logs/screenshots")
SCREENSHOTS_DIR.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Easy-mode: text patterns matched against button / link / submit text
# ---------------------------------------------------------------------------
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

# ---------------------------------------------------------------------------
# Vision Agent configuration
# ---------------------------------------------------------------------------
_ANTHROPIC_API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
_VISION_MODEL = "claude-sonnet-4-5"          # vision-capable model
_VISION_MAX_RETRIES = int(os.environ.get("VISION_MAX_RETRIES", "3"))
_VISION_MAX_TOTAL = int(os.environ.get("VISION_MAX_TOTAL", "50"))

# Shared counter to cap total API calls across a full run
_vision_calls_made: int = 0

_VISION_SYSTEM_PROMPT = """\
You are a web UI analyst helping automate account deletion. You will be shown
a screenshot of a web page. Your task is to find the mechanism for deleting
or closing the user's account.

Return ONLY a single JSON object — no markdown fences, no explanation — using
exactly one of these schemas:

1. If you can identify a clickable element (button, link, checkbox):
   {"action": "click_selector", "value": "<CSS selector>"}

2. If the element has no clear CSS selector but you can pinpoint its position:
   {"action": "click_coords", "value": [<x_pixels>, <y_pixels>]}

3. If account deletion is on a different page you can infer:
   {"action": "navigate", "value": "<full URL>"}

4. If no deletion mechanism is visible on this page:
   {"action": "not_found", "value": null}

Rules:
- Prefer click_selector over click_coords where possible.
- Only target account deletion / close account / deactivate; ignore logout.
- Do NOT include any text outside the JSON object.
"""

_VISION_USER_PROMPT = """\
This is a screenshot of {service_name}'s account settings page (URL: {url}).

Identify the exact mechanism to delete / close / deactivate the account.
Return the JSON as specified in the system prompt.\
"""


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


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


async def _screenshot_b64(page: Page, label: str) -> str:
    """Take a full-page screenshot and return it as a base64 PNG string."""
    safe = re.sub(r"[^\w-]", "_", label)
    path = SCREENSHOTS_DIR / f"{safe}.png"
    await page.screenshot(path=str(path), full_page=True)
    return base64.standard_b64encode(path.read_bytes()).decode()


def _call_vision_api(b64_image: str, service_name: str, url: str) -> dict:
    """
    Call the Anthropic Messages API with the screenshot and return the
    parsed JSON action dict from Claude's response.

    Uses the raw `requests` library to avoid adding the anthropic SDK
    as a hard dependency (it may not be installed in all environments).
    Falls back gracefully if requests is unavailable.
    """
    try:
        import requests  # type: ignore
    except ImportError:
        return {"action": "not_found", "value": None, "error": "requests not installed"}

    if not _ANTHROPIC_API_KEY:
        return {"action": "not_found", "value": None, "error": "ANTHROPIC_API_KEY not set"}

    headers = {
        "x-api-key": _ANTHROPIC_API_KEY,
        "anthropic-version": "2023-06-01",
        "content-type": "application/json",
    }

    payload = {
        "model": _VISION_MODEL,
        "max_tokens": 256,
        "system": _VISION_SYSTEM_PROMPT,
        "messages": [
            {
                "role": "user",
                "content": [
                    {
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": "image/png",
                            "data": b64_image,
                        },
                    },
                    {
                        "type": "text",
                        "text": _VISION_USER_PROMPT.format(
                            service_name=service_name, url=url
                        ),
                    },
                ],
            }
        ],
    }

    try:
        resp = requests.post(
            "https://api.anthropic.com/v1/messages",
            headers=headers,
            json=payload,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
        raw_text = data["content"][0]["text"].strip()
        # Strip optional markdown fences if model ignores the instruction
        raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text, flags=re.S).strip()
        return json.loads(raw_text)
    except Exception as exc:
        return {"action": "not_found", "value": None, "error": str(exc)}


async def _execute_vision_action(page: Page, action: dict, service_name: str) -> bool:
    """
    Execute the action returned by the Claude vision call.
    Returns True if a meaningful action was taken (click or navigate).
    """
    kind = action.get("action")
    value = action.get("value")

    if kind == "click_selector" and value:
        try:
            locator = page.locator(value)
            if await locator.first.is_visible(timeout=4_000):
                await locator.first.click()
                print(f"     [Vision] Clicked selector: {value}")
                return True
            else:
                print(f"     [Vision] Selector not visible: {value}")
        except Exception as exc:
            print(f"     [Vision] click_selector failed ({exc}); trying click_coords fallback")

    if kind == "click_coords" and isinstance(value, list) and len(value) == 2:
        try:
            x, y = int(value[0]), int(value[1])
            await page.mouse.click(x, y)
            print(f"     [Vision] Clicked at coordinates ({x}, {y})")
            return True
        except Exception as exc:
            print(f"     [Vision] click_coords failed: {exc}")

    if kind == "navigate" and value:
        try:
            await page.goto(str(value), timeout=30_000, wait_until="domcontentloaded")
            print(f"     [Vision] Navigated to: {value}")
            return True
        except Exception as exc:
            print(f"     [Vision] navigate failed: {exc}")

    return False


# ---------------------------------------------------------------------------
# Vision Agent pipeline for medium / hard accounts
# ---------------------------------------------------------------------------


async def _process_vision_service(
    page: Page,
    service_name: str,
    url: str,
    difficulty: str,
) -> str:
    """
    Vision Agent loop for a single medium/hard service.

    Returns one of: "submitted" | "vision_not_found" | "sms_blocked" | "failed"
    """
    global _vision_calls_made

    for attempt in range(1, _VISION_MAX_RETRIES + 1):
        # Hard cap on total API calls for the entire run
        if _vision_calls_made >= _VISION_MAX_TOTAL:
            print(
                f"     [Vision] Global API call cap ({_VISION_MAX_TOTAL}) reached — "
                "skipping remaining vision services."
            )
            log_result(
                service_name, url, difficulty,
                "vision_cap_reached",
                f"Global vision API cap of {_VISION_MAX_TOTAL} calls exhausted",
            )
            return "failed"

        print(f"     [Vision] Attempt {attempt}/{_VISION_MAX_RETRIES} for {service_name} …")

        # Screenshot current state
        b64 = await _screenshot_b64(page, f"{service_name}_vision_{attempt}")

        # Call Claude
        _vision_calls_made += 1
        print(f"     [Vision] Calling Claude API (total calls so far: {_vision_calls_made}) …")
        action = _call_vision_api(b64, service_name, url)
        print(f"     [Vision] Response: {action}")

        if action.get("error"):
            print(f"     [Vision] API error: {action['error']}")
            return "failed"

        if action.get("action") == "not_found":
            print(f"     [Vision] Claude says no deletion mechanism visible.")
            if attempt == _VISION_MAX_RETRIES:
                return "vision_not_found"
            # Give up early instead of burning more retries if Claude is confident
            return "vision_not_found"

        # Execute the action
        acted = await _execute_vision_action(page, action, service_name)
        if not acted:
            continue

        # Wait for page to settle
        await page.wait_for_timeout(_POST_CLICK_WAIT_MS)

        # Check SMS block
        if await _is_sms_blocked(page):
            log_result(
                service_name, url, difficulty,
                "sms_blocked",
                "SMS/OTP verification required after vision-guided click",
            )
            await _screenshot_b64(page, f"{service_name}_vision_sms_block")
            return "sms_blocked"

        # If we navigated, loop for another screenshot+analysis pass
        if action.get("action") == "navigate":
            continue

        # For clicks, consider it submitted
        await _screenshot_b64(page, f"{service_name}_vision_after_click")
        log_result(
            service_name, url, difficulty,
            "submitted",
            f"Vision agent clicked deletion mechanism (attempt {attempt})",
        )
        return "submitted"

    return "vision_not_found"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


async def process_service(
    context: BrowserContext,
    domain: str,
    entry: dict,
) -> str:
    """
    Attempt deletion for one service using the shared BrowserContext.

    Returns one of:
        "submitted"        — deletion action completed
        "sms_blocked"      — phone/OTP gate encountered
        "needs_manual"     — easy mode: no button found
        "vision_not_found" — vision mode: Claude couldn't identify deletion path
        "vision_cap_reached" — API quota exhausted
        "manual_required"  — (legacy) medium/hard before vision agent
        "impossible"       — no deletion UI per JDM (handled by erasure engine)
        "failed"           — unexpected exception
    """
    service_name: str = entry.get("name", domain)
    url: str = entry.get("url", "")
    difficulty: str = entry.get("difficulty", "unknown").lower()

    # impossible: skip, handled by legal_erasure_engine
    if difficulty == "impossible":
        log_result(
            service_name, domain, difficulty,
            "impossible",
            "Service does not offer account deletion; addressed by erasure engine",
        )
        return "impossible"

    page: Page = await context.new_page()
    status = "failed"

    try:
        print(f"\n  → [{service_name}] Navigating to {url}")
        await page.goto(url, timeout=30_000, wait_until="domcontentloaded")
        await page.wait_for_timeout(_PAGE_LOAD_WAIT_MS)

        # ── EASY: DOM text-matching ────────────────────────────────────────
        if difficulty == "easy":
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
            await page.screenshot(
                path=str(SCREENSHOTS_DIR / f"{safe_name}.png"), full_page=True
            )
            print(f"     Screenshot → {SCREENSHOTS_DIR / (safe_name + '.png')}")

        # ── MEDIUM / HARD: Vision Agent ────────────────────────────────────
        elif difficulty in ("medium", "hard"):
            if not _ANTHROPIC_API_KEY:
                print(
                    f"  [WARN] ANTHROPIC_API_KEY not set — cannot run Vision Agent "
                    f"for {service_name}. Set the env var and re-run."
                )
                log_result(
                    service_name, domain, difficulty,
                    "manual_required",
                    "Vision agent skipped: ANTHROPIC_API_KEY not configured",
                )
                status = "manual_required"
            else:
                print(f"  [Vision Agent] Processing {service_name} (difficulty={difficulty})")
                status = await _process_vision_service(page, service_name, url, difficulty)
                print(f"  [Vision Agent] Result: {status}")

        else:
            # Unknown difficulty — log and skip
            log_result(service_name, domain, difficulty, "manual_required",
                       f"Unknown difficulty '{difficulty}' — skipping")
            status = "manual_required"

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
        diff = entry.get("difficulty", "").lower()

        if idx > 0 and diff in ("easy", "medium", "hard"):
            print(f"\n  ⏳  Waiting {_BETWEEN_SERVICES_S}s before next service …")
            await asyncio.sleep(_BETWEEN_SERVICES_S)

        status = await process_service(context, domain, entry)
        results[service_name] = status

    return results
