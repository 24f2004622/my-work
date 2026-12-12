"""Interactive helper to generate a Telethon StringSession locally.

Run this on your own machine:
    python scripts/generate_session.py

Automatically saves TELEGRAM_STRING_SESSION into .env (if present) without
printing or sharing secrets elsewhere. Never share or commit .env.
"""

import os
from pathlib import Path
from dotenv import load_dotenv
from telethon.sync import TelegramClient
from telethon.sessions import StringSession


def _save_session_to_env(session_str: str) -> bool:
    env_path = Path(".env")
    if not env_path.exists():
        return False

    lines = env_path.read_text(encoding="utf-8").splitlines()
    updated = False
    new_lines = []
    for line in lines:
        if line.startswith("TELEGRAM_STRING_SESSION="):
            new_lines.append(f"TELEGRAM_STRING_SESSION={session_str}")
            updated = True
        else:
            new_lines.append(line)

    if not updated:
        new_lines.append(f"TELEGRAM_STRING_SESSION={session_str}")

    env_path.write_text("\n".join(new_lines) + "\n", encoding="utf-8")
    return True


def main() -> None:
    load_dotenv()
    raw_id = os.getenv("TELEGRAM_API_ID", "").strip()
    if not raw_id or raw_id == "12345678":
        raw_id = input("Enter TELEGRAM_API_ID (from my.telegram.org): ").strip()
    api_id = int(raw_id)

    api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
    if not api_hash or api_hash == "your_telegram_api_hash_here":
        api_hash = input("Enter TELEGRAM_API_HASH: ").strip()

    with TelegramClient(StringSession(), api_id, api_hash) as client:
        session_str = client.session.save()
        if _save_session_to_env(session_str):
            print("\nSaved TELEGRAM_STRING_SESSION directly into .env (keep .env secret!).\n")
        else:
            print("\n=== TELEGRAM_STRING_SESSION (keep secret, never share or commit!) ===")
            print(session_str)
            print("=====================================================================\n")


if __name__ == "__main__":
    main()
