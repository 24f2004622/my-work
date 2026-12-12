# TDS Project 2 — 24/7 Sleep Agent

An autonomous Telegram userbot powered by **Telethon** and **Google Gemini (`google-genai`)** that:
- Reads messages and attachments from `@tdsiitmbot`
- Runs Python, shell commands, file I/O, and HTTP requests in a per-task workspace
- Reads and replies in your **P2 group** when addressed
- Sends replies from **your Telegram account**
- Checks `@tdsiitmbot` feedback and retries automatically if an answer is rejected
- Exposes a `/health` endpoint so it can run 24/7 in the cloud even when your laptop is closed

> **Security:** Never share or commit `.env`, `*.session`, passwords, OTP codes, or `TELEGRAM_STRING_SESSION`.

## 1. Install dependencies locally

```bash
pip install -r requirements.txt
cp .env.example .env
```

## 2. Get your credentials

1. **Telegram API ID & Hash:** Create an app at [my.telegram.org](https://my.telegram.org).
2. **Gemini API Key:** Create a key at [aistudio.google.com/apikey](https://aistudio.google.com/apikey).
3. **Generate `TELEGRAM_STRING_SESSION` locally:**
   ```bash
   python scripts/generate_session.py
   ```
   Put the resulting string into `.env` as `TELEGRAM_STRING_SESSION=...`.
4. **Set `P2_GROUP`:** Set your P2 group username, invite link, or numeric chat ID in `.env`.

## 3. Test locally

1. Start the agent:
   ```bash
   python main.py
   ```
2. In Telegram, make sure notifications are on (`/notifications on` to `@tdsiitmbot`).
3. Send `/test_agent` to `@tdsiitmbot` to verify your agent reads, computes, and replies from your account.

## 4. Keep it running while you sleep (Cloud Deployment)

Closing your laptop stops a local process. Deploy this repo to a 24/7 cloud host:
- **Render:** Push to a **private** GitHub repo, create a Web Service from `render.yaml`, and set the secret env vars (`TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_STRING_SESSION`, `GEMINI_API_KEY`, `P2_GROUP`). Note: Render's `starter` (always-on) plan won't spin down; if using a free tier elsewhere, keep `/health` pinged or use an always-on host (e.g., Railway, Fly.io, or a small VPS with `docker compose` / `systemd`).
- **Docker (any VPS / Fly.io / Railway):**
  ```bash
  docker build -t tds-sleep-agent .
  docker run -d --restart unless-stopped --env-file .env -p 8080:8080 tds-sleep-agent
  ```
