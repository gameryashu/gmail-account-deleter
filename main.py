"""
main.py — Entry point for gmail-account-deleter.

Pipeline:
  1. Validate credentials.json exists (exit cleanly if not).
  2. Authenticate Gmail via gmail_auth.get_service().
  3. Scan entire inbox → unique sender domains (gmail_scanner).
  4. Cross-reference each domain against JustDeleteMe (justdeleteme).
  5. Print grouped results to console.
  6. Open a single Playwright browser, then for each "easy" service:
       a. Attempt deletion (deletion_engine.process_service).
       b. Watch for + follow confirmation links (confirmation_watcher).
  7. Close browser, call logger.write_summary(), print final report.

Design constraints kept:
  - Single asyncio.run() at the bottom — no nested event loops.
  - No input() calls anywhere.
  - Credentials loaded exclusively from credentials.json + token.json.
  - Every per-service error is caught and logged; the pipeline never crashes.
"""

import asyncio
import sys
from pathlib import Path

from playwright.async_api import async_playwright, Browser, BrowserContext

import gmail_auth
import gmail_scanner
import justdeleteme
import deletion_engine
import confirmation_watcher
import logger


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _check_credentials() -> None:
    """Exit with a clear message if credentials.json is missing."""
    if not Path("credentials.json").exists():
        print(
            "\n[FATAL] 'credentials.json' not found.\n"
            "\nTo fix this:\n"
            "  1. Go to https://console.cloud.google.com/\n"
            "  2. Create a project (or select an existing one).\n"
            "  3. Enable the Gmail API:\n"
            "       APIs & Services → Library → search 'Gmail API' → Enable\n"
            "  4. Create OAuth 2.0 credentials:\n"
            "       APIs & Services → Credentials → Create Credentials\n"
            "       → OAuth client ID → Desktop app → Download JSON\n"
            "  5. Rename the downloaded file to 'credentials.json' and place it\n"
            "     in the same directory as main.py.\n"
            "  6. Re-run: python main.py\n"
        )
        sys.exit(1)


def _print_matches(matched: list[tuple[str, dict]]) -> None:
    """Pretty-print matched services grouped by JustDeleteMe difficulty."""
    groups: dict[str, list[tuple[str, dict]]] = {
        "easy": [],
        "medium": [],
        "hard": [],
        "impossible": [],
        "unknown": [],
    }
    for domain, entry in matched:
        diff = entry.get("difficulty", "unknown").lower()
        groups.setdefault(diff, []).append((domain, entry))

    print("\n" + "=" * 60)
    print("MATCHED SERVICES BY DIFFICULTY")
    print("=" * 60)
    for diff in ("easy", "medium", "hard", "impossible", "unknown"):
        items = groups.get(diff, [])
        if not items:
            continue
        label = diff.upper()
        print(f"\n  [{label}] ({len(items)} services)")
        for domain, entry in items:
            print(f"    • {entry.get('name', domain):30s}  ({domain})")
    print()


# ---------------------------------------------------------------------------
# Async pipeline
# ---------------------------------------------------------------------------

async def _run_pipeline() -> None:
    """Full async pipeline: scan → match → delete → watch → summarise."""

    # 1. Gmail auth
    print("\n[1/6] Authenticating with Gmail …")
    try:
        gmail_service = gmail_auth.get_service()
    except FileNotFoundError as exc:
        print(f"\n[FATAL] {exc}")
        sys.exit(1)
    except Exception as exc:
        print(f"\n[FATAL] Gmail authentication failed: {exc}")
        sys.exit(1)
    print("      ✓ Authenticated.")

    # 2. Scan inbox
    print("\n[2/6] Scanning Gmail inbox for sender domains …")
    try:
        domains = gmail_scanner.get_sender_domains(gmail_service)
    except Exception as exc:
        print(f"\n[FATAL] Inbox scan failed: {exc}")
        sys.exit(1)
    print(f"      ✓ Found {len(domains)} unique sender domains.")

    # 3. Cross-reference with JustDeleteMe
    print("\n[3/6] Fetching JustDeleteMe catalogue and matching domains …")
    matched: list[tuple[str, dict]] = []
    unmatched: list[str] = []

    for domain in domains:
        try:
            entry = justdeleteme.match_domain(domain)
        except Exception as exc:
            print(f"  [WARN] JDM lookup failed for {domain}: {exc}")
            entry = None

        if entry:
            matched.append((domain, entry))
        else:
            unmatched.append(domain)

    print(f"      ✓ {len(matched)} matched / {len(unmatched)} unmatched.")

    if not matched:
        print("\n  No domains matched in JustDeleteMe. Nothing to delete.")
        logger.write_summary()
        return

    # 4. Print grouped summary
    _print_matches(matched)

    # 5. Filter to "easy" only for automated deletion
    easy_services = [
        (domain, entry)
        for domain, entry in matched
        if entry.get("difficulty", "").lower() == "easy"
    ]

    # Log all non-easy matches now so they appear in the CSV
    for domain, entry in matched:
        diff = entry.get("difficulty", "unknown").lower()
        if diff not in ("easy",):
            service_name = entry.get("name", domain)
            if diff == "impossible":
                logger.log_result(service_name, domain, diff, "impossible",
                                  "No deletion option per JustDeleteMe")
            else:
                logger.log_result(service_name, domain, diff, "manual_required",
                                  f"Difficulty '{diff}' — manual action required")

    if not easy_services:
        print("  No 'easy' services found. Skipping automated deletion.")
        logger.write_summary()
        return

    print(f"[4/6] Starting automated deletion for {len(easy_services)} 'easy' service(s) …")

    # 6. Open ONE Playwright browser for the entire session
    async with async_playwright() as pw:
        browser: Browser = await pw.chromium.launch(headless=False, slow_mo=80)
        context: BrowserContext = await browser.new_context(
            user_agent=(
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/120.0.0.0 Safari/537.36"
            ),
            viewport={"width": 1280, "height": 900},
        )

        for idx, (domain, entry) in enumerate(easy_services):
            service_name = entry.get("name", domain)

            if idx > 0:
                delay = deletion_engine._BETWEEN_SERVICES_S
                print(f"\n  ⏳  Rate-limit pause: {delay}s before next service …")
                await asyncio.sleep(delay)

            print(f"\n[5/6] Deleting [{service_name}] ({idx + 1}/{len(easy_services)}) …")

            # Deletion attempt
            try:
                status = await deletion_engine.process_service(context, domain, entry)
            except Exception as exc:
                logger.log_result(service_name, domain,
                                  entry.get("difficulty", ""), "failed", str(exc))
                print(f"  [ERROR] Deletion crashed for {service_name}: {exc}")
                continue

            # Watch for confirmation only if we actually submitted
            if status == "submitted":
                print(f"\n[6/6] Watching for confirmation email [{service_name}] …")
                try:
                    await confirmation_watcher.watch_for_confirmation(
                        service_name, gmail_service, context
                    )
                except Exception as exc:
                    print(f"  [ERROR] Confirmation watcher crashed for {service_name}: {exc}")

        await context.close()
        await browser.close()

    # 7. Final report
    logger.write_summary()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    _check_credentials()
    asyncio.run(_run_pipeline())
