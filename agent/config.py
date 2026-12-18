"""Configuration loader for the TDS sleep agent."""

from dataclasses import dataclass
import os
from pathlib import Path
from dotenv import load_dotenv

load_dotenv()


def _parse_int(value: str | None, default: int) -> int:
    if not value:
        return default
    try:
        return int(value)
    except ValueError:
        return default


def _parse_chat_target(raw: str | None) -> str | int | None:
    if not raw:
        return None
    stripped = raw.strip()
    if not stripped:
        return None
    try:
        return int(stripped)
    except ValueError:
        return stripped.lstrip("@")


@dataclass(frozen=True)
class Config:
    telegram_api_id: int
    telegram_api_hash: str
    telegram_string_session: str
    tds_bot_username: str
    p2_group: str | int | None
    gemini_api_key: str
    gemini_model: str
    aipipe_token: str
    aipipe_model: str
    aipipe_base_url: str
    max_tool_steps: int
    max_retry_turns: int
    port: int
    workspace_root: Path

    @classmethod
    def from_env(cls) -> "Config":
        api_id = _parse_int(os.getenv("TELEGRAM_API_ID"), 0)
        api_hash = os.getenv("TELEGRAM_API_HASH", "").strip()
        string_session = os.getenv("TELEGRAM_STRING_SESSION", "").strip()
        tds_bot = (os.getenv("TDS_BOT_USERNAME") or "tdsiitmbot").strip().lstrip("@")
        p2_group = _parse_chat_target(os.getenv("P2_GROUP"))
        gemini_key = os.getenv("GEMINI_API_KEY", "").strip()
        gemini_model = (os.getenv("GEMINI_MODEL") or "gemini-4-hydrogen").strip()
        aipipe_token = os.getenv("AIPIPE_TOKEN", "").strip()
        aipipe_model = (os.getenv("AIPIPE_MODEL") or "gpt-4.1").strip()
        aipipe_base_url = (os.getenv("AIPIPE_BASE_URL") or "https://aipipe.org/openai/v1").strip().rstrip("/")
        max_tool_steps = _parse_int(os.getenv("MAX_TOOL_STEPS"), 15)
        max_retry_turns = _parse_int(os.getenv("MAX_RETRY_TURNS"), 5)
        port = _parse_int(os.getenv("PORT"), 8080)
        workspace_root = Path(os.getenv("WORKSPACE_ROOT") or "./workspaces").resolve()
        workspace_root.mkdir(parents=True, exist_ok=True)

        return cls(
            telegram_api_id=api_id,
            telegram_api_hash=api_hash,
            telegram_string_session=string_session,
            tds_bot_username=tds_bot,
            p2_group=p2_group,
            gemini_api_key=gemini_key,
            gemini_model=gemini_model,
            aipipe_token=aipipe_token,
            aipipe_model=aipipe_model,
            aipipe_base_url=aipipe_base_url,
            max_tool_steps=max_tool_steps,
            max_retry_turns=max_retry_turns,
            port=port,
            workspace_root=workspace_root,
        )

    def validate_runtime(self) -> None:
        missing = []
        if not self.telegram_api_id:
            missing.append("TELEGRAM_API_ID")
        if not self.telegram_api_hash:
            missing.append("TELEGRAM_API_HASH")
        if not self.telegram_string_session:
            missing.append("TELEGRAM_STRING_SESSION")
        if not self.gemini_api_key and not self.aipipe_token:
            missing.append("GEMINI_API_KEY or AIPIPE_TOKEN")
        if missing:
            raise ValueError(f"Missing required environment variables: {', '.join(missing)}")
