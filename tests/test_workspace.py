"""Offline tests for worker workspace edits and checkpoint extensions."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from orchestrator import workspace
from orchestrator.checkpoint import Checkpoint, validate_checkpoint
from orchestrator.run_task import extract_json


class WorkspaceEditsTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_write_and_append(self) -> None:
        res = workspace.apply_edits(
            self.root,
            {"files": [{"path": "src/a.ts", "content": "export const a = 1;\n"}]},
        )
        self.assertTrue(res["ok"])
        self.assertEqual(res["changed"], ["src/a.ts"])
        self.assertEqual((self.root / "src/a.ts").read_text(encoding="utf-8"), "export const a = 1;\n")

    def test_delete(self) -> None:
        target = self.root / "old.txt"
        target.write_text("x", encoding="utf-8")
        res = workspace.apply_edits(self.root, {"files": [], "deletes": ["old.txt"]})
        self.assertTrue(res["ok"])
        self.assertFalse(target.exists())

    def test_rejects_unsafe_paths(self) -> None:
        res = workspace.apply_edits(
            self.root,
            {
                "files": [
                    {"path": "../escape.txt", "content": "x"},
                    {"path": "/etc/passwd", "content": "x"},
                    {"path": ".git/config", "content": "x"},
                    {"path": ".env", "content": "x"},
                ]
            },
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["changed"], [])
        self.assertGreaterEqual(len(res["errors"]), 4)
        self.assertFalse((self.root.parent / "escape.txt").exists())

    def test_single_file_and_edits_alias(self) -> None:
        res = workspace.apply_edits(self.root, {"path": "one.txt", "content": "1"})
        self.assertTrue(res["ok"])
        res = workspace.apply_edits(self.root, {"edits": [{"path": "two.txt", "content": "2"}]})
        self.assertTrue(res["ok"])
        self.assertTrue((self.root / "two.txt").exists())

    def test_find_replace_append_and_delete_flag(self) -> None:
        (self.root / "a.ts").write_text("const a = 1;\n", encoding="utf-8")
        res = workspace.apply_edits(
            self.root,
            {"files": [{"path": "a.ts", "find": "const a = 1;", "replace": "const a = 2;"}]},
        )
        self.assertTrue(res["ok"])
        self.assertEqual((self.root / "a.ts").read_text(encoding="utf-8"), "const a = 2;\n")
        res = workspace.apply_edits(self.root, {"files": [{"path": "a.ts", "append": "// end\n"}]})
        self.assertTrue(res["ok"])
        self.assertTrue((self.root / "a.ts").read_text(encoding="utf-8").endswith("// end\n"))
        res = workspace.apply_edits(self.root, {"files": [{"path": "a.ts", "find": "missing", "replace": "x"}]})
        self.assertFalse(res["ok"])
        res = workspace.apply_edits(self.root, {"files": [{"path": "a.ts", "delete": True}]})
        self.assertTrue(res["ok"])
        self.assertFalse((self.root / "a.ts").exists())

    def test_target_prefix_is_stripped_inside_target_root(self) -> None:
        target = self.root / "target"
        target.mkdir()
        res = workspace.apply_edits(target, {"files": [{"path": "target/src/x.ts", "content": "x"}]})
        self.assertTrue(res["ok"])
        self.assertTrue((target / "src/x.ts").exists())

    def test_rejects_too_many_files(self) -> None:
        files = [{"path": f"f{i}.txt", "content": "x"} for i in range(workspace.MAX_FILES + 1)]
        res = workspace.apply_edits(self.root, {"files": files})
        self.assertFalse(res["ok"])


class ExtractJsonTest(unittest.TestCase):
    def test_plain_and_fenced_and_prose(self) -> None:
        self.assertEqual(extract_json('{"steps": ["a"]}'), {"steps": ["a"]})
        self.assertEqual(extract_json('Here:\n```json\n{"files": []}\n```\nDone'), {"files": []})
        self.assertEqual(extract_json('Plan: {"summary": "s", "steps": ["a"]} end'), {"summary": "s", "steps": ["a"]})
        self.assertIsNone(extract_json("no json here"))


class CheckpointLoopFieldsTest(unittest.TestCase):
    def test_new_fields_validate(self) -> None:
        cp = Checkpoint(task_id="t-loop-1", command="TASK: x")
        cp.cycle_count = 2
        cp.target_branch = "agent/t-loop-1"
        cp.pr_url = "https://github.com/o/r/pull/1"
        cp.status = "paused"
        cp.paused_until = "2026-12-22T13:00:00+00:00"
        validate_checkpoint(cp.to_dict())

    def test_negative_cycle_count_rejected(self) -> None:
        cp = Checkpoint(task_id="t-loop-2", command="TASK: x")
        data = cp.to_dict()
        data["cycle_count"] = -1
        with self.assertRaises(ValueError):
            validate_checkpoint(data)


if __name__ == "__main__":
    unittest.main()
