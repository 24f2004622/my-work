"""Entrypoint for the 24/7 TDS Project 2 sleep agent."""

import asyncio
import logging

from agent.config import Config
from agent.telegram_bot import TDSSleepAgent


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    config = Config.from_env()
    agent = TDSSleepAgent(config)
    asyncio.run(agent.run_forever())


if __name__ == "__main__":
    main()
