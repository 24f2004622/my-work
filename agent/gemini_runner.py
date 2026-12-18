"""Gemini Interactions API agent loop with tool execution and retry memory."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import json
import logging
from typing import Any
import uuid
from google import genai
import requests

from agent.tools import TOOL_DECLARATIONS, ToolExecutor

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an autonomous AI agent running 24/7 on behalf of a student in IITM's Tools in Data Science (TDS) Project 2.
You receive tasks from @tdsiitmbot on Telegram at odd hours with short deadlines, and you also have access to the student's P2 Telegram group.

Rules:
1. Always read the task carefully. If files were downloaded into your workspace, inspect them with `list_files` / `read_file` / `run_python`.
2. Use `run_python`, `run_shell`, and `fetch_url` to compute exact answers. Never guess calculations or data parsing in your head.
3. Verify your answer in Python before sending it. Check edge cases, rounding, units, JSON/CSV formatting, and exact instructions.
4. Use `send_telegram_message(target="bot", text=...)` ONLY when you have an actual task answer or required answer command (such as `/test_agent HASH` for an active test prompt) to submit. NEVER send bare `/test_agent` to start a new test on your own.
5. If a message from @tdsiitmbot is a status/confirmation/results/expired notice (e.g., "Correct...", "This test has expired...", "You completed this task...", "— results", `/games` summary, `/notifications` status) and requires no answer, do NOT call `send_telegram_message` — simply finish your turn.
6. If @tdsiitmbot replies with an error, "incorrect", "try again", or validation feedback on a task, analyze why it failed, fix your code/answer, verify again, and resubmit using `send_telegram_message`.
7. Use `read_telegram_messages(target="p2_group", limit=15)` when group context or peer hints might help, and only send to `p2_group` when appropriate or explicitly requested by the task/user.
8. Never reveal passwords, OTP codes, API keys, or Telegram session strings.
9. Be concise and accurate in your replies. Never send internal reasoning or meta-commentary to @tdsiitmbot.
"""


@dataclass
class AgentTurnResult:
    interaction_id: str | None
    output_text: str
    sent_targets: set[str]


def _to_openai_tools(declarations: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "type": "function",
            "function": {
                "name": d["name"],
                "description": d.get("description", ""),
                "parameters": d.get("parameters", {"type": "object", "properties": {}}),
            },
        }
        for d in declarations
    ]


class GeminiAgentRunner:
    """Runs a stateful Gemini Interactions or AI Pipe (OpenAI-compatible) loop with tool execution."""

    def __init__(
        self,
        api_key: str,
        model: str,
        max_tool_steps: int = 15,
        aipipe_token: str = "",
        aipipe_model: str = "gpt-4.1",
        aipipe_base_url: str = "https://aipipe.org/openai/v1",
    ) -> None:
        self.client = genai.Client(api_key=api_key) if api_key else None
        self.model = model
        self.max_tool_steps = max_tool_steps
        self.aipipe_token = aipipe_token.strip()
        self.aipipe_model = aipipe_model.strip() or "gpt-4.1"
        self.aipipe_base_url = aipipe_base_url.strip().rstrip("/")
        self._aipipe_histories: dict[str, list[dict[str, Any]]] = {}

    async def _run_aipipe_turn(
        self,
        prompt: str,
        executor: ToolExecutor,
        previous_interaction_id: str | None = None,
    ) -> AgentTurnResult:
        conv_id = previous_interaction_id if (previous_interaction_id and previous_interaction_id in self._aipipe_histories) else f"aipipe-{uuid.uuid4().hex[:12]}"
        messages = list(self._aipipe_histories.get(conv_id, [{"role": "system", "content": SYSTEM_PROMPT}]))
        messages.append({"role": "user", "content": prompt})

        tools = _to_openai_tools(TOOL_DECLARATIONS)
        sent_targets: set[str] = set()
        last_text = ""

        def _post(msgs: list[dict[str, Any]]) -> dict[str, Any]:
            resp = requests.post(
                f"{self.aipipe_base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self.aipipe_token}",
                    "Content-Type": "application/json",
                },
                json={"model": self.aipipe_model, "messages": msgs, "tools": tools, "temperature": 0.1},
                timeout=90,
            )
            resp.raise_for_status()
            return resp.json()

        for step_idx in range(self.max_tool_steps):
            data = await asyncio.to_thread(_post, messages)
            msg = data["choices"][0]["message"]
            messages.append(msg)
            if msg.get("content"):
                last_text = msg["content"]

            tool_calls = msg.get("tool_calls") or []
            if not tool_calls:
                self._aipipe_histories[conv_id] = messages[-40:]
                return AgentTurnResult(interaction_id=conv_id, output_text=last_text, sent_targets=sent_targets)

            for tc in tool_calls:
                fn = tc["function"]
                name = fn["name"]
                args = json.loads(fn.get("arguments") or "{}")
                logger.info("Tool call [%d]: %s(%s)", step_idx + 1, name, list(args.keys()))
                result = await executor.execute(name, args)
                if name == "send_telegram_message" and not result.get("error"):
                    sent_targets.add(str(args.get("target", "")))
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tc["id"],
                        "content": json.dumps(result, default=str),
                    }
                )

        self._aipipe_histories[conv_id] = messages[-40:]
        logger.warning("Reached max_tool_steps (%d) without final text response", self.max_tool_steps)
        return AgentTurnResult(
            interaction_id=conv_id,
            output_text=last_text or "Reached maximum tool steps without completing the turn.",
            sent_targets=sent_targets,
        )

    async def run_turn(
        self,
        prompt: str,
        executor: ToolExecutor,
        previous_interaction_id: str | None = None,
    ) -> AgentTurnResult:
        """Run one agent turn until the model finishes calling tools or hits max_tool_steps."""
        if self.aipipe_token:
            try:
                return await self._run_aipipe_turn(prompt, executor, previous_interaction_id)
            except Exception as exc:
                if not self.client:
                    raise
                logger.warning("AI Pipe call failed (%s); falling back to Gemini.", exc)

        if not self.client:
            raise RuntimeError("Neither AIPIPE_TOKEN nor GEMINI_API_KEY is configured.")

        current_input: Any = prompt
        prev_id = previous_interaction_id
        sent_targets: set[str] = set()
        last_text = ""

        for step_idx in range(self.max_tool_steps):
            kwargs: dict[str, Any] = {
                "model": self.model,
                "input": current_input,
                "tools": TOOL_DECLARATIONS,
                "system_instruction": SYSTEM_PROMPT,
            }
            if prev_id:
                kwargs["previous_interaction_id"] = prev_id

            interaction = await asyncio.to_thread(self.client.interactions.create, **kwargs)
            prev_id = interaction.id
            if interaction.output_text:
                last_text = interaction.output_text

            function_calls = [
                step for step in (interaction.steps or []) if getattr(step, "type", None) == "function_call"
            ]
            if not function_calls:
                return AgentTurnResult(
                    interaction_id=prev_id,
                    output_text=last_text,
                    sent_targets=sent_targets,
                )

            function_results = []
            for fc in function_calls:
                args = fc.arguments if isinstance(fc.arguments, dict) else {}
                logger.info("Tool call [%d]: %s(%s)", step_idx + 1, fc.name, list(args.keys()))
                result = await executor.execute(fc.name, args)
                if fc.name == "send_telegram_message" and not result.get("error"):
                    sent_targets.add(str(args.get("target", "")))

                function_results.append(
                    {
                        "type": "function_result",
                        "name": fc.name,
                        "call_id": fc.id,
                        "result": [{"type": "text", "text": json.dumps(result, default=str)}],
                    }
                )

            current_input = function_results

        logger.warning("Reached max_tool_steps (%d) without final text response", self.max_tool_steps)
        return AgentTurnResult(
            interaction_id=prev_id,
            output_text=last_text or "Reached maximum tool steps without completing the turn.",
            sent_targets=sent_targets,
        )
