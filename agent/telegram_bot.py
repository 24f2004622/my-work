"""Telethon userbot listener, task dispatcher, and health-check server."""

from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
from pathlib import Path
from typing import Any
from aiohttp import web
from telethon import TelegramClient, events
from telethon.sessions import StringSession

from agent.config import Config
from agent.gemini_runner import GeminiAgentRunner
from agent.tools import ToolExecutor

logger = logging.getLogger(__name__)

_IGNORED_BOT_PREFIXES = (
    "correct.",
    "correct!",
    "this test has expired",
    "you completed this task",
    "notifications are on",
    "notifications are off",
)

_IGNORED_BOT_PHRASES = (
    "test again at any time",
    "send /test_agent to start a new test",
    "your agent can receive a task and send a correct answer",
)


def should_ignore_bot_message(msg_text: str, has_media: bool = False) -> bool:
    """Return True for status/confirmation/results notices that must not trigger a reply."""
    stripped = msg_text.strip()
    if not stripped:
        return not has_media
    lowered = stripped.lower()
    if any(lowered.startswith(prefix) for prefix in _IGNORED_BOT_PREFIXES):
        return True
    if any(phrase in lowered for phrase in _IGNORED_BOT_PHRASES):
        return True
    if "— results" in lowered and "marks added:" in lowered:
        return True
    return False


class TDSSleepAgent:
    """24/7 Telegram userbot powered by Gemini Interactions API."""

    def __init__(self, config: Config) -> None:
        self.config = config
        self.client = TelegramClient(
            StringSession(config.telegram_string_session),
            config.telegram_api_id,
            config.telegram_api_hash,
        )
        self.runner = GeminiAgentRunner(
            api_key=config.gemini_api_key,
            model=config.gemini_model,
            max_tool_steps=config.max_tool_steps,
            aipipe_token=config.aipipe_token,
            aipipe_model=config.aipipe_model,
            aipipe_base_url=config.aipipe_base_url,
        )
        self._bot_lock = asyncio.Lock()
        self._group_lock = asyncio.Lock()
        self._bot_interaction_id: str | None = None
        self._bot_retry_count = 0
        self._seen_bot_msg_ids: set[int] = set()
        self._me_id: int | None = None
        self._me_username: str | None = None
        self._bot_entity: Any = None
        self._p2_entity: Any = None

    def _resolve_target(self, target: str) -> Any:
        if target == "bot":
            return self._bot_entity or self.config.tds_bot_username
        if target == "p2_group":
            if self._p2_entity is None and self.config.p2_group is None:
                raise ValueError("P2_GROUP is not configured in environment variables.")
            return self._p2_entity or self.config.p2_group
        raise ValueError(f"Unsupported target '{target}'. Use 'bot' or 'p2_group'.")

    async def send_telegram_message(
        self, target: str, text: str, reply_to_msg_id: int | None = None
    ) -> dict[str, Any]:
        entity = self._resolve_target(target)
        msg = await self.client.send_message(entity, text, reply_to=reply_to_msg_id)
        logger.info("Sent message to %s (id=%s)", target, msg.id)
        return {"ok": True, "target": target, "message_id": msg.id}

    async def read_telegram_messages(self, target: str, limit: int = 10) -> dict[str, Any]:
        entity = self._resolve_target(target)
        messages = await self.client.get_messages(entity, limit=limit)
        items = []
        for m in reversed(messages):
            sender = await m.get_sender()
            sender_name = (
                getattr(sender, "username", None)
                or getattr(sender, "first_name", None)
                or str(m.sender_id)
            )
            items.append(
                {
                    "id": m.id,
                    "date": m.date.isoformat() if m.date else None,
                    "sender": sender_name,
                    "outgoing": bool(m.out),
                    "text": m.raw_text or "",
                    "has_media": bool(m.media),
                }
            )
        return {"target": target, "messages": items}

    async def _download_media_if_present(self, event: events.NewMessage.Event, workspace: Path) -> str | None:
        if not event.message.media:
            return None
        workspace.mkdir(parents=True, exist_ok=True)
        downloaded = await event.message.download_media(file=str(workspace))
        if downloaded:
            rel = Path(downloaded).name
            logger.info("Downloaded attachment to %s", downloaded)
            return rel
        return None

    async def _handle_bot_message(self, event: events.NewMessage.Event) -> None:
        async with self._bot_lock:
            msg_id = event.message.id
            if msg_id in self._seen_bot_msg_ids:
                return
            self._seen_bot_msg_ids.add(msg_id)
            if len(self._seen_bot_msg_ids) > 500:
                self._seen_bot_msg_ids.clear()

            msg_text = event.raw_text or ""
            if should_ignore_bot_message(msg_text, has_media=bool(event.message.media)):
                logger.info("Ignoring non-task status/results message from @%s (msg_id=%s)", self.config.tds_bot_username, msg_id)
                self._bot_retry_count = 0
                return

            workspace = self.config.workspace_root / "bot_tasks"
            attachment = await self._download_media_if_present(event, workspace)

            # Reset retry counter when a brand-new task or test starts
            lowered = msg_text.lower()
            is_feedback = any(
                kw in lowered
                for kw in ("incorrect", "wrong", "try again", "failed", "error", "invalid", "not quite")
            )
            if is_feedback:
                self._bot_retry_count += 1
                if self._bot_retry_count > self.config.max_retry_turns:
                    logger.warning("Max retry turns (%d) reached; pausing auto-retry.", self.config.max_retry_turns)
                    return
            else:
                self._bot_retry_count = 0

            prompt_parts = [
                f"New message from @{self.config.tds_bot_username} (msg_id={msg_id}):",
                msg_text,
            ]
            if attachment:
                prompt_parts.append(f"Attachment downloaded into workspace as: {attachment}")
            if is_feedback:
                prompt_parts.append(
                    f"This is validation feedback (attempt {self._bot_retry_count}/{self.config.max_retry_turns}). "
                    "Analyze what went wrong, fix your calculation/format with Python, verify, and send the corrected answer to 'bot'."
                )
            else:
                prompt_parts.append(
                    "If this is an actionable task or question that requires an answer, solve it using your tools, "
                    "verify your answer, and send the reply to 'bot' using send_telegram_message. "
                    "If it is just a status update, confirmation, results summary, or expired notice with no active task, "
                    "do NOT call send_telegram_message."
                )

            executor = ToolExecutor(
                workspace=workspace,
                send_message_fn=self.send_telegram_message,
                read_messages_fn=self.read_telegram_messages,
            )

            try:
                result = await self.runner.run_turn(
                    prompt="\n\n".join(prompt_parts),
                    executor=executor,
                    previous_interaction_id=self._bot_interaction_id if is_feedback else None,
                )
                self._bot_interaction_id = result.interaction_id

                if "bot" not in result.sent_targets and result.output_text.strip():
                    logger.info("Agent chose not to reply to @%s: %s", self.config.tds_bot_username, result.output_text.strip())
            except Exception:
                logger.exception("Error handling message from @%s", self.config.tds_bot_username)

    async def _handle_p2_group_message(self, event: events.NewMessage.Event) -> None:
        msg_text = event.raw_text or ""
        if not msg_text.strip() and not event.message.media:
            return

        mentioned = bool(self._me_username and f"@{self._me_username.lower()}" in msg_text.lower())
        replied_to_me = False
        if event.is_reply:
            reply_msg = await event.get_reply_message()
            if reply_msg and reply_msg.sender_id == self._me_id:
                replied_to_me = True

        # Only respond in the P2 group when directly addressed/replied to,
        # so the agent does not spam the group on casual peer chat.
        if not (mentioned or replied_to_me):
            return

        async with self._group_lock:
            workspace = self.config.workspace_root / "p2_group"
            attachment = await self._download_media_if_present(event, workspace)
            sender = await event.get_sender()
            sender_name = getattr(sender, "username", None) or getattr(sender, "first_name", None) or "peer"

            prompt_parts = [
                f"Message in P2 group from {sender_name} (msg_id={event.message.id}):",
                msg_text,
            ]
            if attachment:
                prompt_parts.append(f"Attachment downloaded into workspace as: {attachment}")
            prompt_parts.append(
                "Help with this P2 group message using your tools if needed, and reply in 'p2_group' "
                f"(reply_to_msg_id={event.message.id}) using send_telegram_message."
            )

            executor = ToolExecutor(
                workspace=workspace,
                send_message_fn=self.send_telegram_message,
                read_messages_fn=self.read_telegram_messages,
            )
            try:
                result = await self.runner.run_turn(prompt="\n\n".join(prompt_parts), executor=executor)
                if "p2_group" not in result.sent_targets and result.output_text.strip():
                    await self.send_telegram_message(
                        "p2_group", result.output_text.strip(), reply_to_msg_id=event.message.id
                    )
            except Exception:
                logger.exception("Error handling P2 group message")

    async def _start_health_server(self) -> web.AppRunner:
        app = web.Application()

        async def health(_request: web.Request) -> web.Response:
            return web.json_response(
                {
                    "status": "ok",
                    "agent": "tds-sleep-agent",
                    "model": self.config.gemini_model,
                    "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                }
            )

        app.router.add_get("/", health)
        app.router.add_get("/health", health)

        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "0.0.0.0", self.config.port)
        await site.start()
        logger.info("Health server listening on 0.0.0.0:%d", self.config.port)
        return runner

    async def run_forever(self) -> None:
        self.config.validate_runtime()
        health_runner = await self._start_health_server()

        await self.client.start()
        me = await self.client.get_me()
        self._me_id = me.id
        self._me_username = me.username
        logger.info("Logged into Telegram as %s (id=%s)", me.username or me.first_name, me.id)

        self._bot_entity = await self.client.get_entity(self.config.tds_bot_username)
        logger.info("Watching @%s (id=%s)", self.config.tds_bot_username, self._bot_entity.id)

        @self.client.on(events.NewMessage(chats=[self._bot_entity], incoming=True))
        async def on_bot_message(event: events.NewMessage.Event) -> None:
            await self._handle_bot_message(event)

        if self.config.p2_group is not None:
            self._p2_entity = await self.client.get_entity(self.config.p2_group)
            logger.info("Watching P2 group: %s", self.config.p2_group)

            @self.client.on(events.NewMessage(chats=[self._p2_entity], incoming=True))
            async def on_p2_message(event: events.NewMessage.Event) -> None:
                await self._handle_p2_group_message(event)

        try:
            await self.client.run_until_disconnected()
        finally:
            await health_runner.cleanup()
