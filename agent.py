# agent.py
#
# AI Email Monitor — VS Code version
# ────────────────────────────────────────────────────────
# Runs forever. Every CHECK_INTERVAL_SECONDS it:
#   1. Connects to Gmail via IMAP
#   2. Fetches new emails from WATCH_SENDER
#   3. Asks Groq if each email is important
#   4. If important → sends Telegram alert to all chat IDs
#   5. Sleeps then repeats
#
# Run once:  python agent.py
# Stop:      Ctrl + C
#
# Setup:
#   pip install requests python-dotenv
#   Fill in your .env file (see .env template)

import imaplib
import email
import json
import os
import time
import requests
from datetime import datetime
from email.header import decode_header
from pathlib import Path
from dotenv import load_dotenv

# ── Load .env from the same folder as this script ────────
BASE_DIR = Path(__file__).resolve().parent
STATE_DIR = BASE_DIR / "data"
SEEN_EMAILS_FILE = STATE_DIR / "seen_email_ids.json"

load_dotenv(dotenv_path=BASE_DIR / ".env")


def log(msg: str) -> None:
    """Print a timestamped log line."""
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{ts}] {msg}")


def get_int_env(name: str, default: int) -> int:
    """Read a positive integer from the environment, falling back to default."""
    raw_value = os.getenv(name, str(default))
    try:
        value = int(raw_value)
    except ValueError:
        log(f"WARNING: {name} must be an integer. Using default: {default}")
        return default
    if value <= 0:
        log(f"WARNING: {name} must be positive. Using default: {default}")
        return default
    return value

# ── Read all config from .env ─────────────────────────────
GROQ_API_KEY           = os.getenv("GROQ_API_KEY", "")
GROQ_MODEL             = os.getenv("GROQ_MODEL", "llama-3.1-8b-instant")
MY_EMAIL               = os.getenv("MY_EMAIL", "")
EMAIL_APP_PASSWORD     = os.getenv("EMAIL_APP_PASSWORD", "").replace(" ", "")
WATCH_SENDER           = os.getenv("WATCH_SENDER", "")
TELEGRAM_BOT_TOKEN     = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_IDS      = [
    chat_id.strip()
    for chat_id in os.getenv("TELEGRAM_CHAT_IDS", "").split(",")
    if chat_id.strip()
]
CHECK_INTERVAL_SECONDS = get_int_env("CHECK_INTERVAL_SECONDS", 300)
MAX_EMAILS_TO_CHECK    = get_int_env("MAX_EMAILS_TO_CHECK", 10)
AI_DELAY_BETWEEN_EMAILS = get_int_env("AI_DELAY_BETWEEN_EMAILS", 25)
AI_RATE_LIMIT_WAIT      = get_int_env("AI_RATE_LIMIT_WAIT", 30)
AI_MAX_RETRIES          = get_int_env("AI_MAX_RETRIES", 5)

# Fallback when Groq is unavailable (subject/body keyword scan)
URGENT_KEYWORDS = [
    "urgent", "asap", "immediate", "deadline", "critical",
    "action required", "annual report", "submission", "emergency",
]

# ── System prompt for the AI importance classifier ───────
AGENT_SYSTEM_PROMPT = """
You are an email importance classifier agent.

You will receive an email subject and body.
Decide if the email is IMPORTANT or NOT.

IMPORTANT means any of:
- Urgent requests or deadlines
- Meeting invitations or schedule changes
- Critical project updates
- Financial or legal matters
- Direct action required from the recipient

Respond ONLY with valid JSON — no extra text, no markdown fences:
{"important": true, "reason": "one sentence", "whatsapp_alert": "1-2 sentence alert"}

If not important:
{"important": false, "reason": "one sentence", "whatsapp_alert": ""}
""".strip()


# ════════════════════════════════════════════════════════
# HELPERS
# ════════════════════════════════════════════════════════

def validate_config() -> bool:
    """Check all required config is present. Return False if anything is missing."""
    missing = []
    if not GROQ_API_KEY:       missing.append("GROQ_API_KEY")
    if not MY_EMAIL:           missing.append("MY_EMAIL")
    if not EMAIL_APP_PASSWORD: missing.append("EMAIL_APP_PASSWORD")
    if not WATCH_SENDER:       missing.append("WATCH_SENDER")
    if not TELEGRAM_BOT_TOKEN: missing.append("TELEGRAM_BOT_TOKEN")
    if not TELEGRAM_CHAT_IDS:  missing.append("TELEGRAM_CHAT_IDS")

    if missing:
        log(f"ERROR: Missing in .env: {', '.join(missing)}")
        log("Please fill in your .env file and restart.")
        return False

    log("Configuration loaded:")
    log(f"  Monitoring inbox : {MY_EMAIL}")
    log(f"  Watching sender  : {WATCH_SENDER}")
    log(f"  Groq model       : {GROQ_MODEL}")
    log(f"  Telegram alerts  : {len(TELEGRAM_CHAT_IDS)} chat(s)")
    log(f"  Check interval   : every {CHECK_INTERVAL_SECONDS}s ({CHECK_INTERVAL_SECONDS//60}m)")
    return True


def load_seen_email_ids() -> set[bytes]:
    """Load processed IMAP email IDs so restarts do not resend old alerts."""
    if not SEEN_EMAILS_FILE.exists():
        return set()

    try:
        data = json.loads(SEEN_EMAILS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as e:
        log(f"WARNING: Could not read {SEEN_EMAILS_FILE}: {e}")
        return set()

    if not isinstance(data, list):
        log(f"WARNING: {SEEN_EMAILS_FILE} has invalid format. Starting fresh.")
        return set()

    return {str(item).encode("ascii", errors="ignore") for item in data if str(item)}


def save_seen_email_ids(seen_ids: set[bytes]) -> None:
    """Persist processed IMAP email IDs."""
    try:
        STATE_DIR.mkdir(exist_ok=True)
        serializable = sorted(eid.decode("ascii", errors="ignore") for eid in seen_ids)
        SEEN_EMAILS_FILE.write_text(json.dumps(serializable, indent=2), encoding="utf-8")
    except OSError as e:
        log(f"WARNING: Could not save seen email IDs: {e}")


# ════════════════════════════════════════════════════════
# STEP 1 — Connect to Gmail inbox
# ════════════════════════════════════════════════════════

def connect_gmail() -> imaplib.IMAP4_SSL | None:
    """
    Opens an IMAP SSL connection to Gmail.
    Returns the connection object, or None if login fails.

    Why IMAP?
      IMAP lets Python READ emails without deleting them.
      Port 993 = encrypted connection (SSL).
    """
    try:
        imap = imaplib.IMAP4_SSL("imap.gmail.com", 993)
        imap.login(MY_EMAIL, EMAIL_APP_PASSWORD)
        imap.select("INBOX")
        return imap
    except imaplib.IMAP4.error as e:
        log(f"Gmail login failed: {e}")
        log("Check MY_EMAIL and EMAIL_APP_PASSWORD in .env")
        log("App Password guide: myaccount.google.com/apppasswords")
        return None


# ════════════════════════════════════════════════════════
# STEP 2 — Fetch new emails from the watched sender
# ════════════════════════════════════════════════════════

def fetch_new_emails(imap: imaplib.IMAP4_SSL, already_seen: set) -> tuple[list, set]:
    """
    Searches inbox for emails FROM WATCH_SENDER.
    Skips any email ID already in `already_seen`.
    Returns (list_of_new_emails, updated_already_seen).

    The `already_seen` set is how we avoid re-alerting
    on the same email across multiple check cycles.
    """
    status, messages = imap.search(None, f'FROM "{WATCH_SENDER}"')

    if status != "OK" or not messages[0]:
        return [], already_seen

    all_ids   = messages[0].split()
    recent_ids = all_ids[-MAX_EMAILS_TO_CHECK:]   # only last N

    new_emails = []

    for eid in reversed(recent_ids):   # newest first
        if eid in already_seen:
            continue   # skip emails we already processed

        status, msg_data = imap.fetch(eid, "(RFC822)")
        if status != "OK":
            continue

        msg = email.message_from_bytes(msg_data[0][1])

        # ── Decode subject ────────────────────────
        subject = ""
        for part, enc in decode_header(msg.get("Subject", "(no subject)")):
            if isinstance(part, bytes):
                subject += part.decode(enc or "utf-8", errors="replace")
            else:
                subject += str(part)

        # ── Extract plain-text body ───────────────
        body = ""
        if msg.is_multipart():
            for part in msg.walk():
                ct  = part.get_content_type()
                dis = str(part.get("Content-Disposition", ""))
                if ct == "text/plain" and "attachment" not in dis:
                    charset = part.get_content_charset() or "utf-8"
                    body = part.get_payload(decode=True).decode(charset, errors="replace")
                    break
        else:
            charset = msg.get_content_charset() or "utf-8"
            body = msg.get_payload(decode=True).decode(charset, errors="replace")

        new_emails.append({
            "id":      eid,
            "subject": subject.strip(),
            "body":    body.strip()[:1000],
            "from":    msg.get("From", ""),
            "date":    msg.get("Date", ""),
        })

    return new_emails, already_seen


# ════════════════════════════════════════════════════════
# STEP 3 — AI agent judges email importance
# ════════════════════════════════════════════════════════

def keyword_fallback(subject: str, body: str) -> dict:
    """When AI is unavailable, use simple keyword rules so urgent mail is not missed."""
    text = f"{subject} {body}".lower()
    matched = [w for w in URGENT_KEYWORDS if w in text]
    if matched:
        return {
            "important": True,
            "reason": f"AI unavailable — urgent keywords: {', '.join(matched[:3])}",
            "whatsapp_alert": (
                f"Possible urgent email (AI could not verify): {subject}. "
                "Please check your inbox."
            ),
        }
    return {
        "important": False,
        "reason": "AI unavailable — no urgent keywords in subject/body",
        "whatsapp_alert": "",
    }


def ask_ai_agent(subject: str, body: str) -> dict | None:
    """
    Sends subject + body to the AI.
    Returns: {important: bool, reason: str, whatsapp_alert: str}

    Returns None if Groq fails (caller uses keyword_fallback).
    """
    headers = {
        "Authorization": f"Bearer {GROQ_API_KEY}",
        "Content-Type":  "application/json",
    }
    user_msg = f"Email subject: {subject}\n\nEmail body:\n{body[:800]}"

    payload = {
        "model": GROQ_MODEL,
        "messages": [
            {"role": "system", "content": AGENT_SYSTEM_PROMPT},
            {"role": "user",   "content": user_msg},
        ],
        "temperature": 0.2,
        "max_tokens":  200,
    }

    wait = AI_RATE_LIMIT_WAIT
    for attempt in range(1, AI_MAX_RETRIES + 1):
        try:
            resp = requests.post(
                "https://api.groq.com/openai/v1/chat/completions",
                headers=headers,
                json=payload,
                timeout=60,
            )
        except requests.RequestException as e:
            log(f"  Groq network error: {type(e).__name__}")
            return None

        if resp.status_code == 200:
            data = resp.json()
            if not data.get("choices"):
                log("  Empty response from Groq.")
                return None

            content = data["choices"][0]["message"].get("content")
            if not content:
                log("  No content from Groq.")
                return None

            cleaned = content.strip().replace("```json", "").replace("```", "").strip()

            try:
                return json.loads(cleaned)
            except json.JSONDecodeError:
                log("  JSON parse failed for Groq response.")
                return None

        if resp.status_code == 429 and attempt < AI_MAX_RETRIES:
            log(
                f"  Groq rate limit. Attempt {attempt}/{AI_MAX_RETRIES}, "
                f"waiting {wait}s..."
            )
            time.sleep(wait)
            wait = min(wait * 2, 120)
            continue

        detail = ""
        try:
            detail = resp.json().get("error", {}).get("message", resp.text[:120])
        except Exception:
            detail = resp.text[:120]
        log(f"  Groq error {resp.status_code}: {detail}")
        return None

    return None


def classify_email(subject: str, body: str) -> dict:
    """AI classification with keyword fallback when all models fail."""
    result = ask_ai_agent(subject, body)
    if result is not None:
        return result
    log("  AI unavailable for all models — using keyword fallback...")
    return keyword_fallback(subject, body)


# ════════════════════════════════════════════════════════
# STEP 4 — Send Telegram alert to all chat IDs
# ════════════════════════════════════════════════════════

def send_telegram_alerts(subject: str, from_addr: str, alert_text: str) -> None:
    """Send the alert through Telegram Bot API."""
    message = (
        "IMPORTANT EMAIL ALERT\n\n"
        f"From: {from_addr}\n"
        f"Subject: {subject}\n\n"
        f"{alert_text}\n\n"
        "(Sent by your AI email agent)"
    )
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"

    log(f"  Sending Telegram alert to {len(TELEGRAM_CHAT_IDS)} chat(s)...")
    for i, chat_id in enumerate(TELEGRAM_CHAT_IDS, 1):
        try:
            resp = requests.post(
                url,
                json={"chat_id": chat_id, "text": message},
                timeout=30,
            )
            if resp.status_code == 200:
                log(f"  [{i}/{len(TELEGRAM_CHAT_IDS)}] Sent to Telegram chat {chat_id}")
            else:
                log(
                    f"  [{i}/{len(TELEGRAM_CHAT_IDS)}] Telegram send failed for "
                    f"{chat_id}: HTTP {resp.status_code} {resp.text[:120]}"
                )
        except requests.RequestException as e:
            log(
                f"  [{i}/{len(TELEGRAM_CHAT_IDS)}] Telegram send failed for "
                f"{chat_id}: {type(e).__name__}"
            )

# ════════════════════════════════════════════════════════
# MAIN LOOP — runs forever until Ctrl+C
# ════════════════════════════════════════════════════════

def run_agent() -> None:
    """
    The main monitoring loop.

    Each cycle:
      1. Connect to Gmail
      2. Fetch new emails from watched sender
      3. Judge each with AI
      4. Alert via Telegram if important
      5. Sleep, then repeat

    `already_seen` persists across cycles so we
    never send duplicate alerts for the same email.
    """
    log("=" * 55)
    log("   AI Email Monitor — started")
    log("=" * 55)

    if not validate_config():
        return

    log("")
    log("Monitoring started. Press Ctrl+C to stop.")
    log("")

    already_seen = load_seen_email_ids()   # email IDs we have already processed
    if already_seen:
        log(f"Loaded {len(already_seen)} previously processed email ID(s).")
    cycle = 0

    while True:
        cycle += 1
        log(f"─── Cycle {cycle} ───────────────────────────────────────")

        # ── Connect to Gmail ──────────────────────
        imap = connect_gmail()
        if imap is None:
            log(f"Skipping this cycle. Retrying in {CHECK_INTERVAL_SECONDS}s...")
            time.sleep(CHECK_INTERVAL_SECONDS)
            continue

        # ── Fetch new emails ──────────────────────
        new_emails, already_seen = fetch_new_emails(imap, already_seen)

        # Always close connection cleanly
        try:
            imap.close()
            imap.logout()
        except Exception:
            pass

        if not new_emails:
            log(f"No new emails from {WATCH_SENDER}.")
        else:
            log(f"Found {len(new_emails)} new email(s) from {WATCH_SENDER}.")

            for idx, em in enumerate(new_emails):
                log(f"  Checking: {em['subject'][:65]}")

                result = classify_email(em["subject"], em["body"])

                important = result.get("important", False)
                reason    = result.get("reason", "")
                alert     = result.get("whatsapp_alert", "")

                if important:
                    log(f"  IMPORTANT — {reason}")
                    send_telegram_alerts(em["subject"], em["from"], alert)
                else:
                    log(f"  Not important — {reason}")

                already_seen.add(em["id"])
                save_seen_email_ids(already_seen)

                if idx < len(new_emails) - 1:
                    log(f"  Waiting {AI_DELAY_BETWEEN_EMAILS}s before next email (rate limit protection)...")
                    time.sleep(AI_DELAY_BETWEEN_EMAILS)

        # ── Sleep until next cycle ────────────────
        log(f"Next check in {CHECK_INTERVAL_SECONDS}s ({CHECK_INTERVAL_SECONDS//60}m). Waiting...")
        log("")
        time.sleep(CHECK_INTERVAL_SECONDS)


# ── Entry point ───────────────────────────────
if __name__ == "__main__":
    try:
        run_agent()
    except KeyboardInterrupt:
        print("")
        log("Stopped by user (Ctrl+C). Goodbye.")
