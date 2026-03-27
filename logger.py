"""
logger.py — Writes per-service results to CSV and a final summary file.
"""

import csv
import os
from datetime import datetime
from pathlib import Path

LOGS_DIR = Path("logs")
CSV_PATH = LOGS_DIR / "deletion_log.csv"
SUMMARY_PATH = LOGS_DIR / "summary.txt"

CSV_HEADERS = ["timestamp", "service", "domain", "difficulty", "status", "notes"]

_STATUS_COUNTS: dict[str, int] = {
    "deleted": 0,
    "confirmed": 0,
    "submitted": 0,
    "failed": 0,
    "manual_required": 0,
    "impossible": 0,
    "sms_blocked": 0,
    "needs_manual": 0,
    "link_followed": 0,
}


def _ensure_logs_dir() -> None:
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    screenshots_dir = LOGS_DIR / "screenshots"
    screenshots_dir.mkdir(parents=True, exist_ok=True)


def _ensure_csv_headers() -> None:
    _ensure_logs_dir()
    if not CSV_PATH.exists():
        with open(CSV_PATH, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
            writer.writeheader()


def log_result(
    service: str,
    domain: str,
    difficulty: str,
    status: str,
    notes: str = "",
) -> None:
    """Append one row to the CSV log and increment the status counter."""
    _ensure_csv_headers()

    row = {
        "timestamp": datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "service": service,
        "domain": domain,
        "difficulty": difficulty,
        "status": status,
        "notes": notes,
    }

    with open(CSV_PATH, "a", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=CSV_HEADERS)
        writer.writerow(row)

    # Update in-memory counters
    key = status.lower()
    if key in _STATUS_COUNTS:
        _STATUS_COUNTS[key] += 1
    else:
        # Bucket unknown statuses under "failed"
        _STATUS_COUNTS["failed"] += 1

    print(
        f"  [LOG] {service} ({domain}) — difficulty={difficulty} "
        f"status={status}" + (f" — {notes}" if notes else "")
    )


def write_summary() -> None:
    """Write a human-readable summary to summary.txt and print to console."""
    _ensure_logs_dir()

    lines = [
        "=" * 60,
        "GMAIL ACCOUNT DELETER — FINAL SUMMARY",
        f"Generated: {datetime.utcnow().isoformat(timespec='seconds')}Z",
        "=" * 60,
        "",
        f"  Submitted (awaiting confirmation) : {_STATUS_COUNTS['submitted']}",
        f"  Confirmed / Link followed          : "
        f"{_STATUS_COUNTS['confirmed'] + _STATUS_COUNTS['link_followed']}",
        f"  Fully deleted                      : {_STATUS_COUNTS['deleted']}",
        f"  SMS / OTP blocked                  : {_STATUS_COUNTS['sms_blocked']}",
        f"  Needs manual action                : "
        f"{_STATUS_COUNTS['manual_required'] + _STATUS_COUNTS['needs_manual']}",
        f"  Impossible / no deletion           : {_STATUS_COUNTS['impossible']}",
        f"  Failed (errors)                    : {_STATUS_COUNTS['failed']}",
        "",
        f"  Full log : {CSV_PATH.resolve()}",
        f"  Screenshots: {(LOGS_DIR / 'screenshots').resolve()}",
        "=" * 60,
    ]

    text = "\n".join(lines)
    with open(SUMMARY_PATH, "w", encoding="utf-8") as f:
        f.write(text + "\n")

    print("\n" + text)
