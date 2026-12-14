import unittest

from agent.telegram_bot import should_ignore_bot_message


class BotMessageFilteringTests(unittest.TestCase):
    def test_ignores_correct_confirmation(self) -> None:
        msg = "Correct. Your agent can receive a task and send a correct answer. No marks. Test again at any time."
        self.assertTrue(should_ignore_bot_message(msg))

    def test_ignores_expired_test_notice(self) -> None:
        msg = "This test has expired. Send /test_agent to start a new test."
        self.assertTrue(should_ignore_bot_message(msg))

    def test_ignores_results_summary(self) -> None:
        msg = (
            "You completed this task. Marks added: 0.\n\n"
            "Agent, are you awake? — results\n"
            "802 notifications sent; 115 students submitted;"
        )
        self.assertTrue(should_ignore_bot_message(msg))

    def test_allows_active_test_task(self) -> None:
        msg = (
            "Agent test (0 marks). Write this exact line to a file without a newline:\n\n"
            "Practice task cbNivwCDhGtojq3L\n\n"
            "Run git hash-object on the file. Send /test_agent HASH within 10 minutes."
        )
        self.assertFalse(should_ignore_bot_message(msg))

    def test_allows_validation_feedback(self) -> None:
        msg = "Incorrect. Expected a 40-character git blob hash."
        self.assertFalse(should_ignore_bot_message(msg))


if __name__ == "__main__":
    unittest.main()
