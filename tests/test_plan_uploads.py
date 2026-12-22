"""Offline tests for plan uploads, plan revisions and linked checkpoints."""
from __future__ import annotations

import unittest

from orchestrator import plan
from orchestrator.checkpoint import Checkpoint, validate_checkpoint


class PlanPromptUploadsTest(unittest.TestCase):
    def test_build_prompt_includes_uploads(self) -> None:
        text = plan.build_prompt(
            "plan-a", "Goal", "## Goal\nGoal", "### User\nhi", "change it",
            uploads="--- spec.md ---\nUse a blue theme",
        )
        self.assertIn("Uploaded project files", text)
        self.assertIn("Use a blue theme", text)
        self.assertIn("change it", text)

    def test_build_prompt_without_uploads(self) -> None:
        text = plan.build_prompt("plan-a", "", "", "", "hi")
        self.assertNotIn("Uploaded project files", text)


class PlanCheckpointFieldsTest(unittest.TestCase):
    def test_plan_fields_validate(self) -> None:
        cp = Checkpoint(task_id="t-plan-1", command="TASK: Start coding plan plan-a")
        cp.plan_id = "plan-a"
        cp.plan_rev = 3
        validate_checkpoint(cp.to_dict())

    def test_uploads_key_validates(self) -> None:
        cp = Checkpoint(task_id="t-up-1", command="TASK: add feature")
        cp.uploads_key = "up-abc123"
        validate_checkpoint(cp.to_dict())

    def test_negative_plan_rev_rejected(self) -> None:
        cp = Checkpoint(task_id="t-plan-2", command="TASK: x")
        data = cp.to_dict()
        data["plan_rev"] = -1
        with self.assertRaises(ValueError):
            validate_checkpoint(data)


if __name__ == "__main__":
    unittest.main()
