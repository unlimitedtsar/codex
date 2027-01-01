"""Static guardrails for the shared Ministral base instructions."""

from __future__ import annotations

from pathlib import Path
import re
import unittest


PROMPT_PATH = (
    Path(__file__).parent
    / "assets"
    / "ministral-3-8b-reasoning-base-instructions.md"
)


class BaseInstructionsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.prompt = PROMPT_PATH.read_text(encoding="utf-8")
        cls.lower = cls.prompt.lower()

    def test_is_concise_and_tool_agnostic(self) -> None:
        self.assertLess(len(self.prompt), 2000)
        self.assertIn("available tools with their documented arguments", self.lower)
        self.assertIn("make a tool call", self.lower)
        for forbidden in ("primary tool:", "exec first", "cat >", "sed -i", "fix.py"):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, self.lower)

    def test_does_not_force_writes_for_example_code(self) -> None:
        self.assertIn("example code does not require writing a file", self.lower)
        self.assertNotRegex(
            self.lower,
            re.compile(r"(?:every time|always|must).{0,50}(?:write|save).{0,30}code"),
        )

    def test_respects_denial_without_bypass(self) -> None:
        self.assertIn("do not split, disguise, or retry it to bypass", self.lower)
        self.assertIn("current sandbox and approval policy", self.lower)
        self.assertNotIn("break into smaller commands and retry", self.lower)

    def test_terminal_tool_result_stops_calls(self) -> None:
        self.assertIn("do not repeat an identical successful tool call", self.lower)
        self.assertIn('"done": true, "answer": "value"', self.lower)
        self.assertIn("report the `answer` value, not the `done` flag", self.lower)

    def test_diagnoses_test_failures(self) -> None:
        self.assertIn("run it before editing and rerun it after the fix", self.lower)
        self.assertIn("do not skip a test solely because of an import error or warning", self.lower)
        self.assertNotIn("skip running the test", self.lower)

    def test_commit_exception_and_push_boundary(self) -> None:
        self.assertIn(
            "commit only when the user explicitly requests it or applicable project "
            "instructions require it",
            self.lower,
        )
        self.assertIn("push only when the user explicitly requests it", self.lower)

    def test_completion_requires_verification_where_possible(self) -> None:
        self.assertIn(
            "stop using tools once the task is complete and verified where possible",
            self.lower,
        )


if __name__ == "__main__":
    unittest.main()
