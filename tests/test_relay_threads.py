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

    def test_plan_upload_stores_raw_pdf_and_records_kind(self) -> None:
        raw_pdf = b"%PDF-1.4\n" + bytes(range(256))
        payload = relay_app.PlanUploadRequest(
            plan_id="plan-trip9", plan_kind="general",
            files=[relay_app.PlanUploadFile(
                name="guide.pdf", kind="pdf", base64=base64.b64encode(raw_pdf).decode("ascii")
            )],
        )
        puts = []

        async def fake_get(path, allow_404=False, client=None):
            if "plans/index.json" in path:
                return {"content": base64.b64encode(b"[]").decode("ascii"), "sha": "idxsha"}
            return None

        async def fake_put(path, body, allow_404_body=False):
            puts.append((path, body))
            return {}

        async def run():
            with (
                patch.object(relay_app, "_ensure_plans_branch", new=AsyncMock()),
                patch.object(relay_app, "_github_get", side_effect=fake_get),
                patch.object(relay_app, "_github_put", side_effect=fake_put),
            ):
                return await relay_app.plan_upload(payload, authorization="Bearer test-secret")

        res = asyncio.run(run())
        self.assertEqual(res["uploaded"], ["guide.pdf"])
        file_put = [c for c in puts if "/plans/plan-trip9/uploads/guide.pdf" in c[0]][0]
        self.assertEqual(base64.b64decode(file_put[1]["content"]), raw_pdf)
        idx_put = [c for c in puts if c[0].endswith("plans/index.json")][-1]
        items = relay_app.json.loads(base64.b64decode(idx_put[1]["content"]).decode("utf-8"))
        self.assertEqual(items[0]["kind"], "general")
        self.assertEqual(items[0]["uploads"], ["guide.pdf"])

    def test_plan_upload_rejects_non_pdf_bytes(self) -> None:
        with self.assertRaises(Exception) as ctx:
            relay_app._read_upload_item(relay_app.PlanUploadFile(
                name="fake.pdf", kind="pdf", base64=base64.b64encode(b"not a pdf" * 5).decode("ascii")
            ))
        self.assertIn("PDF", str(ctx.exception))

    def test_delete_plan_removes_files_index_and_replies(self) -> None:
        index = [
            {"plan_id": "plan-old", "user_id": "", "kind": "general", "uploads": ["a.pdf"]},
            {"plan_id": "plan-keep", "user_id": "", "uploads": []},
        ]
        index_b64 = base64.b64encode(relay_app.json.dumps(index).encode("utf-8")).decode("ascii")
        old_replies = list(relay_app._REPLIES)
        relay_app._REPLIES[:] = [
            {"plan_id": "plan-old", "message": "old"},
            {"plan_id": "plan-keep", "message": "keep"},
        ]
        deleted = []
        puts = []

        async def fake_get(path, allow_404=False, client=None):
            if "plans/index.json" in path:
                return {"content": index_b64, "sha": "idxsha"}
            if "plans/plan-old.md?ref=" in path:
                return {"sha": "mdsha"}
            if "plans/plan-old/uploads?ref=" in path:
                return [{"type": "file", "name": "a.pdf", "sha": "pdfsha"}]
            return None

        async def fake_delete(path, sha, message):
            deleted.append((path, sha))

        async def fake_put(path, body, allow_404_body=False):
            puts.append((path, body))
            return {}

        async def run():
            with (
                patch.object(relay_app, "_github_get", side_effect=fake_get),
                patch.object(relay_app, "_github_delete_file", side_effect=fake_delete),
                patch.object(relay_app, "_github_put", side_effect=fake_put),
            ):
                return await relay_app.delete_plan("plan-old", authorization="Bearer test-secret")

        try:
            res = asyncio.run(run())
            res_keep = None
            async def run_keep():
                with (
                    patch.object(relay_app, "_github_get", side_effect=fake_get),
                    patch.object(relay_app, "_github_delete_file", side_effect=fake_delete),
                    patch.object(relay_app, "_github_put", side_effect=fake_put),
                ):
                    return await relay_app.delete_plan("plan-missing", authorization="Bearer test-secret")
            with self.assertRaises(relay_app.HTTPException) as ctx:
                asyncio.run(run_keep())
        finally:
            relay_app._REPLIES[:] = old_replies
        self.assertTrue(res["deleted"])
        self.assertEqual(res["removed_files"], ["plans/plan-old.md", "plans/plan-old/uploads/a.pdf"])
        self.assertEqual(len(deleted), 2)
        idx_put = [c for c in puts if c[0].endswith("plans/index.json")][-1]
        remaining = relay_app.json.loads(base64.b64decode(idx_put[1]["content"]).decode("utf-8"))
        self.assertEqual([p["plan_id"] for p in remaining], ["plan-keep"])
        self.assertFalse(any(r.get("plan_id") == "plan-old" for r in relay_app._REPLIES))
        self.assertEqual(ctx.exception.status_code, 404)

    def test_delete_plan_user_cannot_delete_another_users_plan(self) -> None:
        index_b64 = base64.b64encode(relay_app.json.dumps([
            {"plan_id": "plan-owner", "user_id": ""}
        ]).encode("utf-8")).decode("ascii")

        async def fake_get(path, allow_404=False, client=None):
            if "plans/index.json" in path:
                return {"content": index_b64, "sha": "idxsha"}
            return None

        async def run():
            with (
                patch.object(relay_app, "resolve_auth", new=AsyncMock(
                    return_value={"role": "user", "user": {}, "user_id": "u-1234567890ab"}
                )),
                patch.object(relay_app, "_github_get", side_effect=fake_get),
            ):
                return await relay_app.delete_plan("plan-owner", authorization="Bearer u.test")

        with self.assertRaises(relay_app.HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 404)

    def test_delete_thread_removes_history_progress_and_chat_replies(self) -> None:
        old_replies = list(relay_app._REPLIES)
        old_progress = dict(relay_app._CHAT_PROGRESS)
        relay_app._REPLIES[:] = [
            {"thread_id": "web-del1", "kind": "chat", "user_id": "", "message": "owner chat"},
            {"thread_id": "web-del1", "kind": "plan", "plan_id": "web-del1", "user_id": "", "message": "plan reply"},
            {"thread_id": "web-keep", "kind": "chat", "user_id": "", "message": "keep chat"},
            {"thread_id": "web-del1", "kind": "chat", "user_id": "u-other12345678", "message": "other user"},
        ]
        relay_app._CHAT_PROGRESS.clear()
        relay_app._CHAT_PROGRESS.update({
            "c-del": {"thread_id": "web-del1", "user_id": "", "text": "working"},
            "c-keep": {"thread_id": "web-keep", "user_id": "", "text": "working"},
            "c-other": {"thread_id": "web-del1", "user_id": "u-other12345678", "text": "working"},
        })
        deleted = []

        async def fake_get(path, allow_404=False, client=None):
            if "chats/owner/web-del1.json?ref=" in path:
                return {"sha": "threadsha"}
            return None

        async def fake_delete(path, sha, message):
            deleted.append((path, sha))

        async def run():
            with (
                patch.object(relay_app, "_github_get", side_effect=fake_get),
                patch.object(relay_app, "_github_delete_file", side_effect=fake_delete),
            ):
                return await relay_app.delete_thread("web-del1", authorization="Bearer test-secret")

        try:
            res = asyncio.run(run())
            remaining_replies = list(relay_app._REPLIES)
            remaining_progress = dict(relay_app._CHAT_PROGRESS)
        finally:
            relay_app._REPLIES[:] = old_replies
            relay_app._CHAT_PROGRESS.clear()
            relay_app._CHAT_PROGRESS.update(old_progress)
        self.assertTrue(res["deleted"])
        self.assertEqual(res["thread_id"], "web-del1")
        self.assertEqual(res["removed_files"], ["chats/owner/web-del1.json"])
        self.assertEqual(deleted, [("/repos/owner/repo/contents/chats/owner/web-del1.json", "threadsha")])
        self.assertFalse(any(r.get("thread_id") == "web-del1" and r.get("user_id") == "" and r.get("kind") != "plan" for r in remaining_replies))
        self.assertTrue(any(r.get("kind") == "plan" and r.get("plan_id") == "web-del1" for r in remaining_replies))
        self.assertTrue(any(r.get("thread_id") == "web-keep" for r in remaining_replies))
        self.assertTrue(any(r.get("user_id") == "u-other12345678" for r in remaining_replies))
        self.assertNotIn("c-del", remaining_progress)
        self.assertIn("c-other", remaining_progress)
        self.assertIn("c-keep", remaining_progress)

    def test_delete_thread_user_scopes_history_and_replies(self) -> None:
        uid = "u-1234567890ab"
        auth = {"role": "user", "user": {"id": uid}, "user_id": uid}
        old_replies = list(relay_app._REPLIES)
        old_progress = dict(relay_app._CHAT_PROGRESS)
        relay_app._REPLIES[:] = [
            {"thread_id": "web-del2", "kind": "chat", "user_id": uid, "message": "mine"},
            {"thread_id": "web-del2", "kind": "chat", "user_id": "", "message": "owner"},
            {"thread_id": "web-del2", "kind": "chat", "user_id": "u-other12345678", "message": "other"},
            {"thread_id": "web-del2", "kind": "plan", "plan_id": "plan-x", "user_id": uid, "message": "plan"},
        ]
        relay_app._CHAT_PROGRESS.clear()
        relay_app._CHAT_PROGRESS.update({
            "c-mine": {"thread_id": "web-del2", "user_id": uid, "text": "working"},
            "c-owner": {"thread_id": "web-del2", "user_id": "", "text": "working"},
        })
        deleted = []

        async def fake_get(path, allow_404=False, client=None):
            if f"chats/{uid}/web-del2.json?ref=" in path:
                return {"sha": "usersha"}
            return None

        async def fake_delete(path, sha, message):
            deleted.append((path, sha))

        async def run():
            with (
                patch.object(relay_app, "resolve_auth", new=AsyncMock(return_value=auth)),
                patch.object(relay_app, "_github_get", side_effect=fake_get),
                patch.object(relay_app, "_github_delete_file", side_effect=fake_delete),
            ):
                return await relay_app.delete_thread("web-del2", authorization="Bearer u.test")

        try:
            res = asyncio.run(run())
            remaining_replies = list(relay_app._REPLIES)
            remaining_progress = dict(relay_app._CHAT_PROGRESS)
        finally:
            relay_app._REPLIES[:] = old_replies
            relay_app._CHAT_PROGRESS.clear()
            relay_app._CHAT_PROGRESS.update(old_progress)
        self.assertEqual(res["removed_files"], [f"chats/{uid}/web-del2.json"])
        self.assertEqual(deleted, [(f"/repos/owner/repo/contents/chats/{uid}/web-del2.json", "usersha")])
        self.assertFalse(any(r.get("thread_id") == "web-del2" and r.get("user_id") == uid and r.get("kind") == "chat" for r in remaining_replies))
        self.assertTrue(any(r.get("user_id") == "u-other12345678" for r in remaining_replies))
        self.assertTrue(any(r.get("kind") == "plan" and r.get("plan_id") == "plan-x" for r in remaining_replies))
        self.assertNotIn("c-mine", remaining_progress)
        self.assertIn("c-owner", remaining_progress)

    def test_delete_thread_rejects_bad_id(self) -> None:
        async def run():
            return await relay_app.delete_thread("bad id!", authorization="Bearer test-secret")

        with self.assertRaises(relay_app.HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 422)

    def test_dispatch_payload_never_exceeds_ten_fields(self) -> None:
        user_auth = {"role": "user", "user": {}, "user_id": "u-1234567890ab"}
        cases = [
            ({
                "mode": "plan", "thread_id": "plan-trip1", "message": "make itinerary better",
                "client_msg_id": "c-plan-dispatch-a", "plan_id": "plan-trip1", "plan_kind": "general",
                "target_repo": "owner/repo", "upload_key": "chat-file-abc12345",
            }, user_auth),
            ({
                "mode": "project", "thread_id": "web-abc123", "message": "Add feature",
                "client_msg_id": "c-proj-dispatch-a", "plan_id": "plan-trip1",
                "target_repo": "Manueminence/kuzapp", "upload_key": "up-abc123",
                "extra_repos": "nachiopsinternational-star/wewillwewill",
            }, user_auth),
            ({
                "mode": "chat", "thread_id": "web-abc123", "message": "Read file",
                "client_msg_id": "c-chat-dispatch-a", "upload_key": "chat-file-abc12345",
                "target_repo": "owner/repo",
            }, user_auth),
        ]

        class FakeResp:
            status_code = 201
            content = b"{}"
            text = ""
            def json(self):
                return {}

        class FakeClient:
            def __init__(self):
                self.calls = []
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, url, headers=None, json=None):
                self.calls.append({"url": url, "json": json})
                return FakeResp()

        for index, (raw, auth) in enumerate(cases):
            raw = dict(raw)
            raw["client_msg_id"] = raw["client_msg_id"][:-1] + str(index)
            client = FakeClient()

            async def run(raw=raw, auth=auth, client=client):
                with (
                    patch.object(relay_app, "resolve_auth", new=AsyncMock(return_value=auth)),
                    patch.object(relay_app.httpx, "AsyncClient", return_value=client),
                ):
                    return await relay_app.send_command(raw, authorization="Bearer u.test")

            res = asyncio.run(run())
            self.assertTrue(res["dispatched"])
            payload = client.calls[-1]["json"]["client_payload"]
            self.assertLessEqual(len(payload), 10)
            self.assertIn("message", payload)
            self.assertNotIn("action", payload)
            self.assertNotIn("command", payload)
            if raw["mode"] == "plan":
                self.assertNotIn("target_repo", payload)
                self.assertNotIn("upload_key", payload)
                self.assertEqual(payload["plan_id"], "plan-trip1")
                self.assertEqual(payload["plan_kind"], "general")
                self.assertEqual(payload["user_id"], user_auth["user_id"])
            elif raw["mode"] == "chat":
                self.assertNotIn("target_repo", payload)
                self.assertEqual(payload["upload_key"], "chat-file-abc12345")
            else:
                self.assertEqual(payload["target_repo"], "Manueminence/kuzapp")
                self.assertEqual(payload["extra_repos"], "nachiopsinternational-star/wewillwewill")

    def test_dispatch_error_includes_github_message(self) -> None:
        class FakeResp:
            status_code = 422
            content = b"{}"
            text = "bad"
            def json(self):
                return {"message": "No more than 10 properties are allowed; 11 were supplied."}

        class FakeClient:
            async def __aenter__(self):
                return self
            async def __aexit__(self, *args):
                return False
            async def post(self, url, headers=None, json=None):
                return FakeResp()

        raw = {
            "mode": "plan", "thread_id": "plan-trip2", "message": "better",
            "client_msg_id": "c-plan-err-0001", "plan_kind": "general",
        }
        async def run():
            with (
                patch.object(relay_app, "resolve_auth", new=AsyncMock(
                    return_value={"role": "owner", "user": None, "user_id": ""}
                )),
                patch.object(relay_app.httpx, "AsyncClient", return_value=FakeClient()),
            ):
                return await relay_app.send_command(raw, authorization="Bearer test-secret")

        with self.assertRaises(relay_app.HTTPException) as ctx:
            asyncio.run(run())
        self.assertEqual(ctx.exception.status_code, 502)
        self.assertIn("422", ctx.exception.detail)
        self.assertIn("No more than 10 properties", ctx.exception.detail)


class SharedPdfLinkTests(unittest.TestCase):
    def _request(self) -> "relay_app.Request":
        return relay_app.Request({
            "type": "http", "scheme": "http", "method": "POST", "path": "/pdf",
            "query_string": b"", "headers": [(b"host", b"relay.test")],
            "server": ("relay.test", 80),
        })

    def test_publish_pdf_uses_configured_https_origin_and_persists(self) -> None:
        payload = relay_app.PdfPublish(title="Report", html="<!doctype html><html><body>hi</body></html>")
        with (
            patch.object(relay_app, "verify_auth"),
            patch.object(relay_app, "_github_put", new=AsyncMock()) as put,
            patch.dict(os.environ, {"RELAY_URL": "https://relay.test"}),
        ):
            out = asyncio.run(relay_app.publish_pdf(payload, self._request(), authorization="Bearer test-secret"))
        self.assertTrue(out["url"].startswith("https://relay.test/pdf/"), out["url"])
        self.assertEqual(out["id"], out["url"].rsplit("/", 1)[-1])
        self.assertIn(out["id"], put.await_args.args[0])
        sent = put.await_args.args[1]
        self.assertEqual(base64.b64decode(sent["content"]).decode("utf-8"), payload.html)
        self.assertEqual(sent["branch"], relay_app.PLANS_BRANCH)

    def test_view_pdf_falls_back_to_github_after_restart(self) -> None:
        pid = "a" * 12
        html = "<!doctype html><html><body>restored</body></html>"
        stored = base64.b64encode(html.encode("utf-8")).decode("ascii")
        relay_app.PDF_STORE.pop(pid, None)
        with patch.object(relay_app, "_github_get", new=AsyncMock(return_value={"content": stored})):
            res = asyncio.run(relay_app.view_pdf(pid))
        self.assertEqual(res.status_code, 200)
        self.assertIn("restored", res.body.decode("utf-8"))
        self.assertIn("Content-Security-Policy", res.headers)
        self.assertIn(pid, relay_app.PDF_STORE)

    def test_view_pdf_rejects_bad_id(self) -> None:
        with self.assertRaises(relay_app.HTTPException) as ctx:
            asyncio.run(relay_app.view_pdf("../etc/passwd"))
        self.assertEqual(ctx.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
