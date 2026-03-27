# gmail-account-deleter

Automates deletion of online accounts by:
1. Scanning your Gmail inbox for all sender domains
2. Cross-referencing them against the [JustDeleteMe](https://justdeleteme.me) catalogue
3. Navigating each "easy" service's deletion page with Playwright
4. Auto-clicking deletion buttons and following confirmation emails

> **⚠️ Warning:** This tool permanently deletes accounts. Review matched services carefully before running.

---

## Setup

### 1. Install Python dependencies

```bash
pip install -r requirements.txt
playwright install chromium
```

### 2. Create a Google Cloud project and enable Gmail API

1. Go to [https://console.cloud.google.com/](https://console.cloud.google.com/)
2. Create a new project (or select an existing one)
3. Navigate to **APIs & Services → Library**
4. Search for **Gmail API** and click **Enable**
5. Go to **APIs & Services → Credentials**
6. Click **Create Credentials → OAuth client ID**
7. Choose **Desktop app**, give it a name, click **Create**
8. Click **Download JSON** on the created credential
9. Rename the downloaded file to `credentials.json`
10. Place `credentials.json` in the same directory as `main.py`

### 3. Run

```bash
python main.py
```

On first run, a browser window will open for you to authorize access to your Gmail account.  
After granting access, `token.json` is saved and **subsequent runs require no browser interaction**.

---

## What happens during a run

| Step | What it does |
|------|-------------|
| **Gmail scan** | Reads every message in your inbox, extracts the `From:` header, deduplicates sender domains |
| **JDM match** | Fetches `sites.json` from JustDeleteMe and fuzzy-matches each domain |
| **Console report** | Prints matched services grouped by difficulty (easy / medium / hard / impossible) |
| **Auto-deletion** | For each **easy** service: opens the deletion page, locates and clicks the delete button |
| **Confirmation watching** | Polls Gmail every 30 s (up to 10 min) for confirmation emails; auto-follows any confirmation links |
| **Summary** | Writes log files and prints a final count |

Medium / hard / impossible services are logged but **not touched automatically**.

---

## Output files

| Path | Contents |
|------|----------|
| `logs/deletion_log.csv` | Per-service rows: timestamp, service, domain, difficulty, status, notes |
| `logs/summary.txt` | Human-readable final counts |
| `logs/screenshots/<ServiceName>.png` | Screenshot of the deletion page after the button was clicked |
| `logs/screenshots/<ServiceName>_confirm_N.png` | Screenshot of each followed confirmation link |

### Status values in the CSV

| Status | Meaning |
|--------|---------|
| `submitted` | Delete button clicked successfully |
| `confirmed` | Confirmation link found and followed |
| `sms_blocked` | Service required phone/OTP — human action needed |
| `needs_manual` | Delete button not found — log the URL and do it yourself |
| `manual_required` | Difficulty is medium/hard — not automated |
| `impossible` | Service offers no deletion per JustDeleteMe |
| `failed` | An unexpected error occurred (see notes column) |

---

## Configuration

No `.env` file is required. Everything is driven by `credentials.json` (OAuth app) and `token.json` (user token, auto-generated).

If you want to adjust rate limiting or polling intervals, edit the constants at the top of `deletion_engine.py` and `confirmation_watcher.py`.

---

## Security notes

- `credentials.json` and `token.json` grant access to your Gmail. **Never commit them to version control.**
- Add both to `.gitignore`:
  ```
  credentials.json
  token.json
  ```
- The tool requests two Gmail scopes: `gmail.readonly` (scan) and `gmail.modify` (to interact with confirmation emails).
