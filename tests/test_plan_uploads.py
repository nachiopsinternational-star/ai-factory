"""Offline tests for plan uploads, plan revisions and linked checkpoints."""
from __future__ import annotations

import unittest
from unittest.mock import patch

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


class PlanKindTests(unittest.TestCase):
    def test_normalize_kind(self) -> None:
        self.assertEqual(plan.normalize_kind("general"), "general")
        self.assertEqual(plan.normalize_kind(" development "), "development")
        self.assertEqual(plan.normalize_kind("weird"), "development")
        self.assertEqual(plan.normalize_kind(""), "development")

    def test_general_prompt_covers_non_software_topics(self) -> None:
        text = plan.PLAN_SYSTEM_GENERAL.lower()
        for word in ("travel", "money", "trade", "real estate", "event"):
            self.assertIn(word, text)
        self.assertNotIn("autonomous software factory", text)

    def test_general_prompt_requests_real_booking_and_product_links(self) -> None:
        text = plan.PLAN_SYSTEM_GENERAL.lower()
        for word in ("hotels", "tickets", "products to buy", "booking", "web_search", "markdown links", "never invent a url"):
            self.assertIn(word, text)
        self.assertIn("<!--TOOL:", plan.PLAN_SYSTEM_GENERAL)
        self.assertNotIn("}}-->", plan.PLAN_SYSTEM_GENERAL)

    def test_general_prompt_has_strong_travel_itinerary_sections(self) -> None:
        text = plan.PLAN_SYSTEM_GENERAL.lower()
        for phrase in (
            "day-by-day itinerary",
            "trip snapshot",
            "route, transport and stops",
            "booking checklist",
            "packing and preparation",
            "safety, weather and backups",
            "make the itinerary strong",
        ):
            self.assertIn(phrase, text)

    def test_travel_note_is_added_only_for_travel_plans(self) -> None:
        trip_prompt = plan.build_prompt(
            "plan-trip", "5 day Paris trip", "## Goal\nParis trip", "", "make it better", kind="general",
        )
        self.assertIn("This is a travel plan", trip_prompt)
        dev_prompt = plan.build_prompt(
            "plan-app", "Build an app", "", "", "make it better", kind="development",
        )
        self.assertNotIn("This is a travel plan", dev_prompt)

    def test_clean_upload_text_and_bad_pdf(self) -> None:
        self.assertEqual(plan._clean_upload_text("a\x00b\x7f  c"), "a b c")
        self.assertEqual(plan.extract_pdf_text(b"not a pdf"), "")

    def test_load_uploads_extracts_pdf_text(self) -> None:
        class FakeResp:
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, limit=-1):
                return b"%PDF-1.4 fake"

        items = [{"name": "guide.pdf", "download_url": "https://example.test/guide.pdf"}]
        with (
            patch.dict("os.environ", {"GITHUB_TOKEN": "test-token"}),
            patch.object(plan, "_gh_request", return_value=items),
            patch.object(plan.urllib.request, "urlopen", return_value=FakeResp()),
            patch.object(plan, "extract_pdf_text", return_value="Day 1: drive to Varanasi") as extract,
        ):
            out = plan.load_uploads("owner/repo", "plan-trip")
        extract.assert_called_once()
        self.assertIn("guide.pdf (PDF)", out)
        self.assertIn("Day 1: drive to Varanasi", out)

    def test_render_and_parse_kind_roundtrip(self) -> None:
        doc_md = plan.render_doc(
            "plan-g", 2, "2026-12-25T00:00:00+00:00", "Trip to Paris",
            "## Goal\nTrip", "## Conversation\nhi", kind="general",
        )
        self.assertIn("- Kind: general", doc_md)
        parsed = plan.parse_doc(doc_md)
        self.assertEqual(parsed["kind"], "general")
        self.assertEqual(parsed["rev"], 2)

    def test_general_plan_uses_general_prompt_and_skips_project_push(self) -> None:
        captured: dict = {}
        saved: dict = {}

        def fake_ask(prompt, system=None, max_tokens=None, timeout=60):
            captured["prompt"] = prompt
            captured["system"] = system
            return {
                "ok": True,
                "text": "Trip plan ready.\n<!-- PLAN:START -->\n## Goal\n5-day Paris trip\n## Step-by-step plan\n1. Book flights\n<!-- PLAN:END -->",
                "model_id": "chat-gemini-flash-lite",
                "error": "",
                "tokens": 12,
            }

        def fake_put(repo, path, text, message, sha=None):
            saved["text"] = text
            return True

        with (
            patch.object(plan, "_ensure_branch"),
            patch.object(plan, "_get_repo_file", return_value=(None, None)),
            patch.object(plan, "load_uploads", return_value=""),
            patch.object(plan.chat, "ask", side_effect=fake_ask),
            patch.object(plan, "_put_repo_file", side_effect=fake_put),
            patch.object(plan, "_update_index") as update,
            patch.object(plan, "_list_upload_names", return_value=[]),
            patch.object(plan, "_push_plan_change_to_projects") as push,
        ):
            result = plan.run_turn("plan-gen", "Plan a 5 day trip to Paris", "owner/repo", kind="general")
        self.assertTrue(result["ok"])
        self.assertEqual(result["plan_kind"], "general")
        self.assertEqual(captured["system"], plan.PLAN_SYSTEM_GENERAL)
        self.assertIn("Plan kind: general", captured["prompt"])
        self.assertIn("- Kind: general", saved["text"])
        self.assertEqual(update.call_args.args[1]["kind"], "general")
        push.assert_not_called()

    def test_development_plan_keeps_architecture_prompt_and_pushes_projects(self) -> None:
        captured: dict = {}

        def fake_ask(prompt, system=None, max_tokens=None, timeout=60):
            captured["system"] = system
            return {
                "ok": True,
                "text": "Plan ready.\n<!-- PLAN:START -->\n## Goal\nShop app\n## Features / Changes\n- Cart\n<!-- PLAN:END -->",
                "model_id": "chat-gemini-flash-lite",
                "error": "",
                "tokens": 8,
            }

        with (
            patch.object(plan, "_ensure_branch"),
            patch.object(plan, "_get_repo_file", return_value=(None, None)),
            patch.object(plan, "load_uploads", return_value=""),
            patch.object(plan.chat, "ask", side_effect=fake_ask),
            patch.object(plan, "_put_repo_file", return_value=True),
            patch.object(plan, "_update_index") as update,
            patch.object(plan, "_list_upload_names", return_value=[]),
            patch.object(plan, "_push_plan_change_to_projects", return_value=["t-1"]) as push,
        ):
            result = plan.run_turn("plan-dev", "Build a shop app", "owner/repo", kind="development")
        self.assertTrue(result["ok"])
        self.assertEqual(result["plan_kind"], "development")
        self.assertEqual(captured["system"], plan.PLAN_SYSTEM)
        self.assertEqual(update.call_args.args[1]["kind"], "development")
        push.assert_called_once()

    def test_existing_doc_kind_wins_over_new_kind(self) -> None:
        existing = plan.render_doc(
            "plan-x", 1, "2026-12-25T00:00:00+00:00", "Trip", "## Goal\nTrip", "", kind="general",
        )
        captured: dict = {}

        def fake_ask(prompt, system=None, max_tokens=None, timeout=60):
            captured["system"] = system
            return {"ok": True, "text": "<!-- PLAN:START -->\n## Goal\nTrip 2\n<!-- PLAN:END -->", "model_id": "m", "error": "", "tokens": 1}

        with (
            patch.object(plan, "_ensure_branch"),
            patch.object(plan, "_get_repo_file", return_value=(existing, "sha1")),
            patch.object(plan, "load_uploads", return_value=""),
            patch.object(plan.chat, "ask", side_effect=fake_ask),
            patch.object(plan, "_put_repo_file", return_value=True),
            patch.object(plan, "_update_index"),
            patch.object(plan, "_list_upload_names", return_value=[]),
            patch.object(plan, "_push_plan_change_to_projects") as push,
        ):
            result = plan.run_turn("plan-x", "add day 4", "owner/repo", kind="development")
        self.assertEqual(result["plan_kind"], "general")
        self.assertEqual(captured["system"], plan.PLAN_SYSTEM_GENERAL)
        push.assert_not_called()

    def test_split_response_general_default_reply(self) -> None:
        reply, plan_md = plan.split_response(
            "<!-- PLAN:START -->\n## Goal\nX\n<!-- PLAN:END -->", "", "fallback", kind="general",
        )
        self.assertEqual(reply, "Plan updated. Tell me what to change next.")
        self.assertIn("## Goal", plan_md)

    def test_plan_turn_searches_and_keeps_booking_link(self) -> None:
        replies = [
            {
                "ok": True,
                "text": '<!--TOOL:{"name":"web_search","query":"Paris hotels booking"}-->',
                "model_id": "chat-gemini-flash-lite", "error": "", "tokens": 5,
            },
            {
                "ok": True,
                "text": (
                    "I found a hotel option.\n<!-- PLAN:START -->\n## Goal\nParis trip\n"
                    "## Where to stay\n- [Hotel A](https://hotel.example.com/book)\n<!-- PLAN:END -->"
                ),
                "model_id": "chat-gemini-flash-lite", "error": "", "tokens": 7,
            },
        ]
        prompts: list[str] = []
        saved: dict = {}

        def fake_ask(prompt, system=None, max_tokens=None, timeout=60):
            prompts.append(prompt)
            return replies.pop(0)

        def fake_put(repo, path, text, message, sha=None):
            saved["text"] = text
            return True

        results = [{"title": "Hotel A", "url": "https://hotel.example.com/book", "snippet": "Book a room"}]
        with (
            patch.object(plan, "_ensure_branch"),
            patch.object(plan, "_get_repo_file", return_value=(None, None)),
            patch.object(plan, "load_uploads", return_value=""),
            patch.object(plan.chat, "ask", side_effect=fake_ask),
            patch.object(plan.chat, "web_search", return_value=results) as search,
            patch.object(plan, "_put_repo_file", side_effect=fake_put),
            patch.object(plan, "_update_index"),
            patch.object(plan, "_list_upload_names", return_value=[]),
            patch.object(plan, "_push_plan_change_to_projects"),
        ):
            result = plan.run_turn("plan-trip2", "Plan a Paris trip with a hotel", "owner/repo", kind="general")
        self.assertTrue(result["ok"])
        search.assert_called_once()
        self.assertEqual(result["tokens"], 12)
        self.assertEqual(len(prompts), 2)
        self.assertIn("Tool results from live web tools", prompts[1])
        self.assertIn("https://hotel.example.com/book", prompts[1])
        self.assertIn("https://hotel.example.com/book", saved["text"])
        self.assertNotIn("TOOL:", result["reply"])

    def test_plan_tool_search_limit(self) -> None:
        state = {"searches": plan.PLAN_MAX_SEARCHES, "pages": 0}
        with patch.object(plan.chat, "web_search") as search:
            out = plan.run_plan_tools([("web_search", {"query": "more"})], state)
        search.assert_not_called()
        self.assertIn("limit", out[0].lower())

    def test_plan_tool_reads_page(self) -> None:
        state = {"searches": 0, "pages": 0}
        with patch.object(plan.chat, "fetch_page", return_value={"ok": True, "url": "https://example.com", "text": "Page words"}) as fetch:
            out = plan.run_plan_tools([("fetch_page", {"url": "https://example.com"})], state)
        fetch.assert_called_once()
        self.assertIn("Page words", out[0])
        self.assertEqual(state["pages"], 1)


if __name__ == "__main__":
    unittest.main()
