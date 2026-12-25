"""Offline tests for relay chat thread history, progress and video validation."""
from __future__ import annotations

import asyncio
import base64
import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ.setdefault("GITHUB_REPO", "owner/repo")
os.environ.setdefault("GITHUB_TOKEN", "test-token")
os.environ.setdefault("RELAY_SECRET", "test-secret")
os.environ.setdefault("VAPID_PRIVATE_KEY", "test-key")

from pydantic import ValidationError  # noqa: E402
from relay import app as relay_app  # noqa: E402


class RelayThreadTests(unittest.TestCase):
    def test_clean_turns_trims_oldest(self) -> None:
        turns = [{"role": "user", "content": f"m{i}"} for i in range(20)]
        clean = relay_app._clean_turns(turns)
        self.assertLessEqual(len(clean), relay_app.THREAD_MAX_TURNS)
        self.assertEqual(clean[-1]["content"], "m19")

    def test_clean_turns_caps_chars(self) -> None:
        turns = [{"role": "user", "content": "x" * 4000} for _ in range(6)]
        clean = relay_app._clean_turns(turns)
        self.assertLessEqual(sum(len(t["content"]) for t in clean), relay_app.THREAD_MAX_CHARS)

    def test_clean_turns_skips_bad_items(self) -> None:
        clean = relay_app._clean_turns([None, "bad", {"role": "assistant"}, {"role": "user", "content": " hi "}])
        self.assertEqual(clean, [{"role": "user", "content": "hi"}])

    def test_thread_model_rejects_bad_id(self) -> None:
        with self.assertRaises(ValidationError):
            relay_app.InternalThreadAppend(thread_id="bad id!")

    def test_progress_model_validates_client_id(self) -> None:
        with self.assertRaises(ValidationError):
            relay_app.ChatProgressRequest(client_msg_id="short")
        ok = relay_app.ChatProgressRequest(client_msg_id="c-12345678", thread_id="web-abc123", text="Searching")
        self.assertEqual(ok.client_msg_id, "c-12345678")

    def test_memory_key_maps_owner(self) -> None:
        self.assertEqual(relay_app._memory_key(""), "owner")
        self.assertEqual(relay_app._memory_key("u-1234567890ab"), "u-1234567890ab")
        self.assertEqual(relay_app._memory_key("evil/../x"), "owner")

    def test_plan_kind_is_normalized_for_plan_mode(self) -> None:
        raw = {
            "mode": "plan",
            "thread_id": "plan-trip1",
            "message": "Trip to Paris",
            "client_msg_id": "c-plan-12345678",
            "plan_kind": "general",
        }
        item = relay_app.normalize_command(raw)
        self.assertEqual(item["plan_kind"], "general")
        self.assertEqual(item["plan_id"], "plan-trip1")

    def test_plan_kind_rejects_unknown_value(self) -> None:
        with self.assertRaises(Exception) as ctx:
            relay_app.normalize_command({
                "mode": "plan",
                "thread_id": "plan-trip1",
                "message": "Trip",
                "client_msg_id": "c-plan-12345678",
                "plan_kind": "space",
            })
        self.assertIn("plan_kind", str(ctx.exception))

    def test_plan_kind_ignored_outside_plan_mode(self) -> None:
        item = relay_app.normalize_command({
            "mode": "chat",
            "thread_id": "web-abc123",
            "message": "hello",
            "client_msg_id": "c-chat-12345678",
            "plan_kind": "general",
        })
        self.assertEqual(item["plan_kind"], "")

    def test_video_model_rejects_bad_base64(self) -> None:
        with self.assertRaises(ValidationError):
            relay_app.ChatVideoUploadRequest(data="not valid base64!!")

    def test_video_model_limits_title(self) -> None:
        data = base64.b64encode(b"x" * 24).decode("ascii")
        with self.assertRaises(ValidationError):
            relay_app.ChatVideoUploadRequest(data=data, title="x" * 91)

    def test_video_upload_saves_mp4(self) -> None:
        raw = b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 32
        payload = relay_app.ChatVideoUploadRequest(
            data=base64.b64encode(raw).decode("ascii"), title="Ocean", duration=12
        )

        async def run():
            with (
                patch.object(relay_app, "_ensure_plans_branch", new=AsyncMock()),
                patch.object(relay_app, "_github_put", new=AsyncMock()) as put,
            ):
                res = await relay_app.chat_video_upload(payload, authorization="Bearer test-secret")
            return res, put

        res, put = asyncio.run(run())
        self.assertTrue(res["video_key"].startswith("chat-vid-"))
        self.assertEqual(res["duration"], 12)
        args = put.await_args.args
        self.assertIn("uploads/chat/video/", str(args[0]))
        self.assertEqual(args[1]["branch"], relay_app.PLANS_BRANCH)

    def test_video_upload_rejects_non_mp4(self) -> None:
        raw = b"not an mp4 at all" + b"\x00" * 20
        payload = relay_app.ChatVideoUploadRequest(data=base64.b64encode(raw).decode("ascii"))

        async def run():
            with (
                patch.object(relay_app, "_ensure_plans_branch", new=AsyncMock()),
                patch.object(relay_app, "_github_put", new=AsyncMock()),
            ):
                return await relay_app.chat_video_upload(payload, authorization="Bearer test-secret")

        with self.assertRaises(Exception) as ctx:
            asyncio.run(run())
        self.assertIn("MP4", str(ctx.exception))

    def test_chat_file_model_validates_kind_and_key(self) -> None:
        with self.assertRaises(ValidationError):
            relay_app.ChatFileRequest(name="a.txt", kind="exe")
        with self.assertRaises(ValidationError):
            relay_app.ChatFileRequest(name="a.txt", upload_key="bad key!")
        ok = relay_app.ChatFileRequest(name="..\\evil/notes.txt", mime="text/markdown", kind="TEXT", text="hi")
        self.assertEqual(ok.name, "notes.txt")
        self.assertEqual(ok.kind, "text")

    def test_chat_file_text_upload_saves_json(self) -> None:
        payload = relay_app.ChatFileRequest(name="notes.md", mime="text/markdown", kind="text", text="# Plan\nShip Friday")

        async def run():
            with (
                patch.object(relay_app, "_ensure_plans_branch", new=AsyncMock()),
                patch.object(relay_app, "_github_get", new=AsyncMock(return_value=None)),
                patch.object(relay_app, "_github_put", new=AsyncMock()) as put,
            ):
                res = await relay_app.chat_file_upload(payload, authorization="Bearer test-secret")
            return res, put

        res, put = asyncio.run(run())
        self.assertTrue(res["upload_key"].startswith("chat-file-"))
        self.assertEqual(res["kind"], "text")
        self.assertEqual(res["name"], "notes.md")
        args = put.await_args.args
        self.assertIn(f"uploads/chat/file/{res['upload_key']}.json", str(args[0]))
        self.assertEqual(args[1]["branch"], relay_app.PLANS_BRANCH)
        stored = relay_app.json.loads(base64.b64decode(args[1]["content"]).decode("utf-8"))
        self.assertEqual(stored["text"], "# Plan\nShip Friday")
        self.assertEqual(stored["mime"], "text/markdown")

    def test_chat_file_pdf_upload_saves_pdf_and_meta(self) -> None:
        raw = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n"
        payload = relay_app.ChatFileRequest(
            name="report.pdf", kind="pdf", base64=base64.b64encode(raw).decode("ascii")
        )

        async def run():
            with (
                patch.object(relay_app, "_ensure_plans_branch", new=AsyncMock()),
                patch.object(relay_app, "_github_get", new=AsyncMock(return_value=None)),
                patch.object(relay_app, "_github_put", new=AsyncMock()) as put,
            ):
                res = await relay_app.chat_file_upload(payload, authorization="Bearer test-secret")
            return res, put

        res, put = asyncio.run(run())
        self.assertEqual(res["kind"], "pdf")
        self.assertEqual(put.await_count, 2)
        paths = [str(call.args[0]) for call in put.await_args_list]
        self.assertTrue(any(p.endswith(".pdf") for p in paths))
        self.assertTrue(any(p.endswith(".json") for p in paths))
        pdf_call = [call for call in put.await_args_list if str(call.args[0]).endswith(".pdf")][0]
        self.assertEqual(base64.b64decode(pdf_call.args[1]["content"]), raw)

    def test_chat_file_pdf_upload_rejects_non_pdf(self) -> None:
        payload = relay_app.ChatFileRequest(
            name="fake.pdf", kind="pdf", base64=base64.b64encode(b"not a pdf" * 10).decode("ascii")
        )

        async def run():
            with (
                patch.object(relay_app, "_ensure_plans_branch", new=AsyncMock()),
                patch.object(relay_app, "_github_get", new=AsyncMock(return_value=None)),
                patch.object(relay_app, "_github_put", new=AsyncMock()),
            ):
                return await relay_app.chat_file_upload(payload, authorization="Bearer test-secret")

        with self.assertRaises(Exception) as ctx:
            asyncio.run(run())
        self.assertIn("PDF", str(ctx.exception))

    def test_internal_chat_file_returns_text(self) -> None:
        meta = {"name": "data.csv", "mime": "text/csv", "kind": "text", "text": "a,b\n1,2", "bytes": 8}
        encoded = {"content": base64.b64encode(relay_app.json.dumps(meta).encode("utf-8")).decode("ascii")}

        async def run():
            with patch.object(relay_app, "_github_get", new=AsyncMock(return_value=encoded)):
                return await relay_app.internal_chat_file("chat-file-abc12345", authorization="Bearer test-secret")

        res = asyncio.run(run())
        self.assertEqual(res["kind"], "text")
        self.assertEqual(res["text"], "a,b\n1,2")
        self.assertEqual(res["name"], "data.csv")


if __name__ == "__main__":
    unittest.main()
