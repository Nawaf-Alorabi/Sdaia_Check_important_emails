# AI Email Monitor

A small Python agent that watches a Gmail inbox for messages from one sender, asks a Groq chat model whether each message is important, and sends Telegram alerts for important email.

## Features

- Monitors Gmail through IMAP over SSL.
- Filters messages by sender.
- Classifies email importance with a Groq chat model.
- Falls back to keyword matching if the AI request fails.
- Sends alerts through Telegram Bot API.
- Persists processed email IDs locally to avoid duplicate alerts after restart.

## Requirements

- Python 3.10 or newer.
- A Gmail app password with IMAP enabled.
- A Groq API key.
- A Telegram bot token and chat ID.

## Setup

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
Copy-Item .env.example .env
```

Edit `.env` with your real values. Do not commit `.env`.

## Run

```powershell
python agent.py
```

Stop the agent with `Ctrl+C`.

## Configuration

| Variable | Description |
| --- | --- |
| `GROQ_API_KEY` | API key used for model classification. |
| `GROQ_MODEL` | Groq model ID. Defaults to `llama-3.1-8b-instant`. |
| `MY_EMAIL` | Gmail address to monitor. |
| `EMAIL_APP_PASSWORD` | Gmail app password, not your normal account password. |
| `WATCH_SENDER` | Email address or sender string to watch. |
| `TELEGRAM_BOT_TOKEN` | Telegram bot token from BotFather. |
| `TELEGRAM_CHAT_IDS` | Comma-separated Telegram chat IDs. |
| `CHECK_INTERVAL_SECONDS` | Delay between inbox checks. |
| `MAX_EMAILS_TO_CHECK` | Number of recent matching emails to inspect per cycle. |
| `AI_DELAY_BETWEEN_EMAILS` | Delay between AI checks. |
| `AI_RATE_LIMIT_WAIT` | Initial wait after a Groq rate limit. |
| `AI_MAX_RETRIES` | Retry count per model. |

## Local Files

Runtime state is stored under `data/` and ignored by Git. `__pycache__/` and `.env` are also ignored.

## Telegram Setup

1. Create a bot with BotFather and copy the token into `TELEGRAM_BOT_TOKEN`.
2. Send a message to your bot from the Telegram account or group that should receive alerts.
3. Open `https://api.telegram.org/bot<token>/getUpdates` in a browser and copy the `chat.id` value into `TELEGRAM_CHAT_IDS`.


## License

No license has been selected yet. Add one before publishing if you want others to use or modify the code.
