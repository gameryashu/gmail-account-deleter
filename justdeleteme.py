"""
justdeleteme.py — Fetches and queries the JustDeleteMe dataset.

Live source: https://raw.githubusercontent.com/justdeleteme/justdelete.me/master/sites.json

Each entry in sites.json looks like:
  {
    "name": "Spotify",
    "url": "https://www.spotify.com/account/overview/",
    "difficulty": "medium",
    "domains": ["spotify.com"]          ← optional field
  }

  difficulty values: "easy" | "medium" | "hard" | "impossible"
"""

import re
from functools import lru_cache
from typing import Optional

import requests

_SITES_JSON_URL = (
    "https://raw.githubusercontent.com/justdeleteme/justdelete.me/master/sites.json"
)

_REQUEST_TIMEOUT = 15  # seconds


@lru_cache(maxsize=1)
def _load_sites() -> list[dict]:
    """Download and cache the full JustDeleteMe sites list."""
    try:
        resp = requests.get(_SITES_JSON_URL, timeout=_REQUEST_TIMEOUT)
        resp.raise_for_status()
        return resp.json()
    except Exception as exc:
        print(f"[ERROR] Failed to fetch JustDeleteMe sites.json: {exc}")
        return []


def _normalise(s: str) -> str:
    """Lowercase, strip leading 'www.', keep only alphanum + dots + hyphens."""
    s = s.lower().strip()
    s = re.sub(r"^www\.", "", s)
    return s


def _service_domains(entry: dict) -> list[str]:
    """
    Return all matchable domain fragments for a JustDeleteMe entry.
    Prefers the explicit 'domains' list; falls back to deriving from 'url'.
    """
    fragments: list[str] = []

    # Explicit domains list (not all entries have this)
    for d in entry.get("domains", []):
        fragments.append(_normalise(d))

    # Derive from the deletion URL hostname
    url: str = entry.get("url", "")
    m = re.search(r"https?://([^/]+)", url)
    if m:
        host = _normalise(m.group(1))
        if host and host not in fragments:
            fragments.append(host)

    # Also add the service name slug (e.g. "github")
    name_slug = re.sub(r"[^a-z0-9]", "", entry.get("name", "").lower())
    if name_slug and name_slug not in fragments:
        fragments.append(name_slug)

    return fragments


def match_domain(domain: str) -> Optional[dict]:
    """
    Fuzzy-match a sender domain against the JustDeleteMe catalogue.

    Strategy (in priority order):
      1. Exact match on any of the service's domain fragments.
      2. Sender domain contains a service fragment (e.g. "mail.spotify.com" → "spotify.com").
      3. A service fragment contains the sender domain.

    Returns the matched entry dict (with keys: name, url, difficulty) or None.
    """
    sites = _load_sites()
    domain_norm = _normalise(domain)

    # Collect candidate scores so the tightest match wins
    best: Optional[dict] = None
    best_score: int = 0  # higher is better

    for entry in sites:
        fragments = _service_domains(entry)
        for frag in fragments:
            if not frag:
                continue

            if domain_norm == frag:
                score = 3
            elif frag in domain_norm:
                score = 2
            elif domain_norm in frag:
                score = 1
            else:
                continue

            if score > best_score:
                best_score = score
                best = entry

    return best


def get_all_easy() -> list[dict]:
    """Return all JustDeleteMe entries where difficulty == 'easy'."""
    return [e for e in _load_sites() if e.get("difficulty", "").lower() == "easy"]
