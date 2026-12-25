"""Offline tests for the chat agent: tools, markers, search parsing, vision and memory."""
from __future__ import annotations

import unittest
from unittest.mock import patch

from orchestrator import chat

DDG_SAMPLE = (
    '<div class="result results_links">'
    '<a rel="nofollow" class="result__a" '
    'href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fexample.com%2Fhotels&rut=x">Best <b>Hotels</b></a>'
    '<a class="result__snippet" href="https://example.com/hotels">Top <b>10</b> stays in Paris</a>'
    '</div>'
)

OK = lambda text, tokens=1: {  # noqa: E731
    "ok": True, "text": text, "model_id": "chat-test", "error": "", "tokens": tokens,
}


class _FakeResponse:
    def __init__(self, body: str) -> None:
        self._body = body.encode("utf-8")

    def read(self, *args) -> bytes:
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


class ChatMarkerTests(unittest.TestCase):
    def test_generate_image_markdown(self) -> None:
        markdown, url = chat.generate_image_markdown("a red cat [toy]")
        self.assertTrue(markdown.startswith("!["))
        self.assertNotIn("[toy]", markdown.split("](")[0])
        self.assertIn("image.pollinations.ai/prompt/", url)
        self.assertIn("width=1024", url)

    def test_generate_image_aspects(self) -> None:
        _md, wide = chat.generate_image_markdown("sea", "wide")
        _md, tall = chat.generate_image_markdown("tree", "portrait")
        self.assertIn("width=1280", wide)
        self.assertIn("height=720", wide)
        self.assertIn("width=720", tall)
        self.assertIn("height=1280", tall)

    def test_video_marker_format(self) -> None:
        marker = chat.video_artifact_marker("chat-vid-abc123", 'A "quoted" title')
        self.assertIn('<artifact type="video"', marker)
        self.assertIn("&quot;quoted&quot;", marker)
        self.assertIn('"key": "chat-vid-abc123"', marker)
        self.assertTrue(marker.endswith("</artifact>"))

    def test_video_filter_command(self) -> None:
        cmd = chat._video_filter_command(["a.img", "b.img"], 1280, 720, "out.mp4")
        joined = " ".join(cmd)
        self.assertEqual(cmd[0], "ffmpeg")
        self.assertIn("zoompan=", joined)
        self.assertIn("d=72", joined)
        self.assertIn("concat=n=2:v=1:a=0[v]", joined)
        self.assertIn("libx264", joined)
        self.assertEqual(cmd[-1], "out.mp4")

    def test_render_video_needs_ffmpeg(self) -> None:
        with patch.object(chat, "_find_ffmpeg", return_value=""):
            raw, error = chat._render_video([b"img"], 1280, 720)
        self.assertEqual(raw, b"")
        self.assertIn("ffmpeg", error)

    def test_video_filter_command_uses_binary_path(self) -> None:
        cmd = chat._video_filter_command(["a.img"], 720, 1280, "out.mp4", "/tmp/ffmpeg")
        self.assertEqual(cmd[0], "/tmp/ffmpeg")
        self.assertIn("s=720x1280", " ".join(cmd))

    def test_create_video_fails_with_too_few_scenes(self) -> None:
        seen: list[str] = []
        with patch.object(chat, "_download_pollinations_image", return_value=None):
            result = chat.create_video("ocean waves", progress=seen.append)
        self.assertFalse(result["ok"])
        self.assertIn("scenes", result["error"])
        self.assertTrue(any("scene 1" in msg.lower() for msg in seen))

    def test_create_video_success_uploads_and_returns_marker(self) -> None:
        with (
            patch.object(chat, "_download_pollinations_image", return_value=b"\xff\xd8jpeg"),
            patch.object(chat, "_render_video", return_value=(b"mp4data", "")) as render,
            patch.object(chat, "upload_chat_video", return_value="chat-vid-0123456789") as upload,
        ):
            result = chat.create_video("ocean waves", aspect="portrait")
        self.assertTrue(result["ok"])
        self.assertEqual(result["seconds"], 12)
        self.assertIn('<artifact type="video"', result["marker"])
        self.assertEqual(render.call_args.args[1:], (720, 1280))
        upload.assert_called_once()
        self.assertEqual(upload.call_args.args[2], 12)

    def test_extract_tool_calls(self) -> None:
        text = '<!--TOOL:{"name":"web_search","query":"paris hotels"}-->'
        calls = chat.extract_tool_calls(text)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], "web_search")
        self.assertEqual(calls[0][1]["query"], "paris hotels")
        self.assertEqual(chat.strip_tool_calls(text), "")

    def test_broken_tool_marker_is_ignored(self) -> None:
        self.assertEqual(chat.extract_tool_calls("<!--TOOL:{bad json}-->"), [])

    def test_memory_markers(self) -> None:
        text = "Hello <!--MEMORY:User likes dark mode--> world"
        self.assertEqual(chat.extract_memories(text), ["User likes dark mode"])
        self.assertEqual(chat.strip_memories(text).replace("  ", " "), "Hello world")


class ChatWebTests(unittest.TestCase):
    def test_ddg_parser(self) -> None:
        parser = chat._DDGParser()
        parser.feed(DDG_SAMPLE)
        self.assertEqual(len(parser.results), 1)
        result = parser.results[0]
        self.assertEqual(result["url"], "https://example.com/hotels")
        self.assertEqual(" ".join(result["title"].split()), "Best Hotels")
        self.assertEqual(" ".join(result["snippet"].split()), "Top 10 stays in Paris")

    def test_web_search_parses_results(self) -> None:
        with patch.object(chat.urllib.request, "urlopen", return_value=_FakeResponse(DDG_SAMPLE)):
            results = chat.web_search("paris", limit=3)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["url"], "https://example.com/hotels")
        self.assertEqual(results[0]["snippet"], "Top 10 stays in Paris")

    def test_fetch_page_blocks_local_addresses(self) -> None:
        self.assertFalse(chat.fetch_page("http://localhost:8000")["ok"])
        self.assertFalse(chat.fetch_page("http://169.254.169.254/latest/meta-data/")["ok"])
        self.assertFalse(chat.fetch_page("file:///etc/passwd")["ok"])


class ChatAnswerTests(unittest.TestCase):
    def test_image_command_skips_model(self) -> None:
        with patch.object(chat, "_call_model") as call:
            result = chat.answer("/image a sunset over the sea")
        call.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertIn("image.pollinations.ai", result["text"])

    def test_image_command_accepts_aspect(self) -> None:
        with patch.object(chat, "_call_model") as call:
            result = chat.answer("/image wide a sunset over the sea")
        call.assert_not_called()
        self.assertIn("width=1280", result["text"])
        self.assertIn("height=720", result["text"])

    def test_video_command_skips_model(self) -> None:
        marker = chat.video_artifact_marker("chat-vid-0123456789", "Ocean waves")
        with (
            patch.object(chat, "_call_model") as call,
            patch.object(chat, "create_video", return_value={"ok": True, "seconds": 12, "marker": marker}) as make,
        ):
            result = chat.answer("/video ocean waves")
        call.assert_not_called()
        make.assert_called_once()
        self.assertEqual(make.call_args.kwargs.get("aspect"), "landscape")
        self.assertTrue(result["ok"])
        self.assertIn('<artifact type="video"', result["text"])
        self.assertIn("12-second video", result["text"])

    def test_video_command_reports_failure(self) -> None:
        with (
            patch.object(chat, "_call_model") as call,
            patch.object(chat, "create_video", return_value={"ok": False, "error": "ffmpeg missing"}),
        ):
            result = chat.answer("/video portrait ocean waves")
        call.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertIn("could not create the video", result["text"].lower())
        self.assertIn("ffmpeg missing", result["text"])

    def test_tool_loop_searches_then_answers(self) -> None:
        replies = [
            OK('<!--TOOL:{"name":"web_search","query":"hotels in Paris"}-->', 5),
            OK("Here are good hotels in Paris.", 7),
        ]
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = list(messages)
            return replies.pop(0) if replies else OK("done")

        search_results = [{"title": "Hotel A", "url": "https://example.com", "snippet": "Nice"}]
        with (
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "web_search", return_value=search_results) as search,
            patch.object(chat, "save_memories") as save,
        ):
            result = chat.answer("find hotels in paris", memories=[])
        self.assertTrue(result["ok"])
        self.assertEqual(result["text"], "Here are good hotels in Paris.")
        self.assertEqual(result["tokens"], 12)
        search.assert_called_once_with("hotels in Paris")
        save.assert_not_called()
        tool_message = str(captured["messages"][-1].get("content"))
        self.assertIn("Search results for: hotels in Paris", tool_message)

    def test_image_tool_adds_markdown(self) -> None:
        replies = [
            OK('<!--TOOL:{"name":"generate_image","prompt":"blue robot"}-->', 2),
            OK("Here is your robot.", 2),
        ]

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            return replies.pop(0) if replies else OK("done")

        with (
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("draw a blue robot", memories=[])
        self.assertIn("Here is your robot.", result["text"])
        self.assertIn("image.pollinations.ai", result["text"])

    def test_video_tool_adds_artifact(self) -> None:
        replies = [
            OK('<!--TOOL:{"name":"generate_video","prompt":"ocean waves","aspect":"portrait"}-->', 2),
            OK("Here is your ocean video.", 2),
        ]

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            return replies.pop(0) if replies else OK("done")

        marker = chat.video_artifact_marker("chat-vid-0123456789", "Ocean waves")
        with (
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
            patch.object(chat, "create_video", return_value={"ok": True, "seconds": 12, "marker": marker}) as make,
        ):
            result = chat.answer("make a video of ocean waves", memories=[])
        self.assertIn("Here is your ocean video.", result["text"])
        self.assertIn('<artifact type="video"', result["text"])
        self.assertEqual(make.call_args.kwargs.get("aspect"), "portrait")

    def test_save_memory_marker_persists_fact(self) -> None:
        with (
            patch.object(chat, "_call_model", return_value=OK("Done. <!--MEMORY:User lives in Pune-->")),
            patch.object(chat, "save_memories") as save,
        ):
            result = chat.answer("I live in Pune", memories=[])
        self.assertEqual(result["text"], "Done.")
        save.assert_called_once_with("", ["User lives in Pune"])

    def test_photo_is_sent_to_model_and_memory_in_system(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = messages
            captured["system"] = system
            return OK("It is a cat.")

        with (
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("What is this?", image={"mime": "image/png", "data": "AAAA"}, memories=["User likes cats"])
        self.assertTrue(result["ok"])
        content = captured["messages"][0]["content"]
        self.assertIsInstance(content, list)
        self.assertTrue(any(part.get("type") == "image" and part.get("data") == "AAAA" for part in content))
        self.assertIn("User likes cats", captured["system"])

    def test_deep_think_prepends_reasoning_block(self) -> None:
        replies = [OK("First reason carefully.", 2), OK("Final answer text.", 3)]

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            return replies.pop(0) if replies else OK("done")

        with (
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("/think why is the sky blue", memories=[])
        self.assertTrue(result["text"].startswith("<think>"))
        self.assertIn("First reason carefully.", result["text"])
        self.assertIn("Final answer text.", result["text"])

    def test_forced_search_prefix(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["system"] = system
            captured["messages"] = messages
            return OK("Answer from results.")

        results = [{"title": "Winner", "url": "https://example.com", "snippet": "A won"}]
        with (
            patch.object(chat, "web_search", return_value=results) as search,
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("/search who won", memories=[])
        search.assert_called_once_with("who won")
        self.assertIn("Answer from results.", result["text"])
        self.assertIn("https://example.com", str(captured["messages"][0]["content"]))
        self.assertIn("search results", (captured["system"] or "").lower())

    def test_provider_failure_reports_error(self) -> None:
        failure = {"ok": False, "text": "Could not get an answer now.", "model_id": "", "error": "x:Timeout", "tokens": 0}
        with patch.object(chat, "_call_model", return_value=failure):
            result = chat.answer("hello", memories=[])
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "x:Timeout")


class ChatContextTests(unittest.TestCase):
    def test_help_command_skips_model(self) -> None:
        with patch.object(chat, "_call_model") as call:
            result = chat.answer("/help")
        call.assert_not_called()
        self.assertTrue(result["ok"])
        self.assertIn("/research", result["text"])

    def test_history_is_injected_before_current_message(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = messages
            return OK("Your name is Sam.")

        history = [
            {"role": "user", "content": "My name is Sam."},
            {"role": "assistant", "content": "Hello Sam."},
        ]
        with patch.object(chat, "_call_model", side_effect=fake_call), patch.object(chat, "save_memories"):
            result = chat.answer("What is my name?", memories=[], history=history)
        self.assertEqual(result["text"], "Your name is Sam.")
        messages = captured["messages"]
        self.assertEqual(messages[0]["content"], "My name is Sam.")
        self.assertEqual(messages[1]["role"], "assistant")
        self.assertEqual(messages[-1]["role"], "user")
        self.assertIn("What is my name?", str(messages[-1]["content"]))

    def test_link_is_read_automatically(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = messages
            captured["system"] = system
            return OK("Summary.")

        page = {"ok": True, "url": "https://example.com/a", "text": "Page says hello"}
        with (
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
            patch.object(chat, "fetch_page", return_value=page) as fetch,
        ):
            chat.answer("summarize https://example.com/a", memories=[])
        fetch.assert_called_once()
        self.assertIn("Page says hello", str(captured["messages"][-1]["content"]))
        self.assertIn("shared links", captured["system"] or "")

    def test_image_url_is_attached_for_vision(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = messages
            return OK("A cat.")

        fake_image = {"mime": "image/png", "data": "iVBORw0KGgo="}
        with (
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
            patch.object(chat, "fetch_image_from_url", return_value=fake_image) as fetch_img,
        ):
            chat.answer("what is this? https://example.com/cat.png", memories=[])
        fetch_img.assert_called_once_with("https://example.com/cat.png")
        content = captured["messages"][-1]["content"]
        self.assertIsInstance(content, list)
        self.assertTrue(any(p.get("type") == "image" and p.get("data") == "iVBORw0KGgo=" for p in content))

    def test_progress_updates_during_tools(self) -> None:
        replies = [OK('<!--TOOL:{"name":"web_search","query":"paris"}-->'), OK("Done.")]
        updates: list[str] = []
        with (
            patch.object(chat, "_call_model", side_effect=lambda *a, **k: replies.pop(0)),
            patch.object(chat, "web_search", return_value=[{"title": "Paris", "url": "https://example.com", "snippet": "x"}]),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("find paris", memories=[], progress=updates.append)
        self.assertTrue(result["ok"])
        self.assertTrue(any("Searching the web" in item for item in updates))
        self.assertTrue(any("Writing the answer" in item for item in updates))

    def test_history_text_removes_heavy_blocks(self) -> None:
        open_think = "<" + "think>"
        close_think = "</" + "think>"
        sep = chr(10)
        raw = (
            "Hello " + open_think + "secret plan" + close_think + " "
            '<artifact type="html" title="x"><b>hi</b></artifact> '
            '<document type="pdf" title="y">body</document> '
            '<!-- FOLLOWUPS:START -->' + sep + '- More?' + sep + '<!-- FOLLOWUPS:END -->'
        )
        cleaned = chat._history_text(raw)
        self.assertNotIn("<artifact", cleaned)
        self.assertNotIn("<document", cleaned)
        self.assertNotIn("body", cleaned)
        self.assertNotIn("secret plan", cleaned)
        self.assertNotIn("FOLLOWUPS", cleaned)
        self.assertIn("Hello", cleaned)

    def test_fetch_image_from_url_reads_png(self) -> None:
        png = b"\x89PNG\r\n\x1a\n" + b"\x00" * 20

        class Headers:
            def get(self, key, default=""):
                return "image/png" if key == "Content-Type" else default

        class Resp:
            headers = Headers()

            def read(self, *args):
                return png

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with (
            patch.object(chat, "_is_public_url", return_value=True),
            patch.object(chat.urllib.request, "urlopen", return_value=Resp()),
        ):
            image = chat.fetch_image_from_url("https://example.com/cat.png")
        self.assertIsNotNone(image)
        self.assertEqual(image["mime"], "image/png")
        self.assertTrue(image["data"])


class GeminiVisionTests(unittest.TestCase):
    def test_gemini_vision_wire_format_and_thought_filter(self) -> None:
        captured: dict = {}

        def fake_post(url, headers, body, timeout=60):
            captured["url"] = url
            captured["body"] = body
            return {
                "candidates": [
                    {"content": {"parts": [{"text": "hidden", "thought": True}, {"text": "A red cat."}]}}
                ],
                "usageMetadata": {"totalTokenCount": 11},
            }

        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "What is this?"},
                {"type": "image", "mime": "image/jpeg", "data": "AAAA"},
            ],
        }]
        with patch.object(chat, "_post_json", side_effect=fake_post):
            text, tokens = chat._ask_gemini_messages("test-key", "gemini-3.5-flash-lite", messages, system="vision test")
        self.assertEqual(text, "A red cat.")
        self.assertEqual(tokens, 11)
        self.assertIn("gemini-3.5-flash-lite:generateContent", captured["url"])
        parts = captured["body"]["contents"][0]["parts"]
        self.assertEqual(parts[0], {"text": "What is this?"})
        self.assertEqual(parts[1], {"inline_data": {"mime_type": "image/jpeg", "data": "AAAA"}})
        self.assertEqual(captured["body"]["systemInstruction"]["parts"][0]["text"], "vision test")

    def test_openai_vision_wire_format(self) -> None:
        captured: dict = {}

        def fake_post(url, headers, body, timeout=60):
            captured["body"] = body
            return {"choices": [{"message": {"content": "A dog."}}], "usage": {"total_tokens": 9}}

        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "Look"},
                {"type": "image", "mime": "image/png", "data": "BBBB"},
            ],
        }]
        with patch.object(chat, "_post_json", side_effect=fake_post):
            text, tokens = chat._ask_openai_messages(
                "https://api.groq.com/openai/v1/chat/completions", "k", "vision-model", messages
            )
        self.assertEqual(text, "A dog.")
        wire = captured["body"]["messages"][1]["content"]
        self.assertEqual(wire[1]["type"], "image_url")
        self.assertTrue(wire[1]["image_url"]["url"].startswith("data:image/png;base64,BBBB"))

    def test_vision_falls_back_to_next_gemini_model(self) -> None:
        calls: list[str] = []

        def fake_gemini(key, model, messages, system=None, max_tokens=None, timeout=60):
            calls.append(model)
            if len(calls) == 1:
                raise RuntimeError("model not found")
            return "A cat.", 4

        messages = [{
            "role": "user",
            "content": [
                {"type": "text", "text": "hi"},
                {"type": "image", "mime": "image/jpeg", "data": "AAAA"},
            ],
        }]
        with (
            patch.dict(chat.os.environ, {"GEMINI_API_KEY": "test-key"}, clear=True),
            patch.object(chat, "_ask_gemini_messages", side_effect=fake_gemini),
        ):
            result = chat._call_model(messages)
        self.assertTrue(result["ok"])
        self.assertEqual(calls[0], "gemini-3.5-flash-lite")
        self.assertEqual(calls[1], "gemini-2.0-flash")
        self.assertIn("gemini-2.0-flash", result["model_id"])

    def test_messages_have_image_detection(self) -> None:
        self.assertFalse(chat._messages_have_image([{"role": "user", "content": "hi"}]))
        self.assertTrue(chat._messages_have_image([{"role": "user", "content": [{"type": "image", "data": "x"}]}]))


class ChatFileTests(unittest.TestCase):
    def test_fetch_chat_file_text(self) -> None:
        data = {"name": "notes.txt", "mime": "text/plain", "kind": "text", "text": "hello"}
        with patch.object(chat, "_relay_request", return_value=data) as req:
            out = chat.fetch_chat_file("chat-file-abc12345")
        self.assertEqual(out["kind"], "text")
        self.assertEqual(out["text"], "hello")
        self.assertEqual(out["name"], "notes.txt")
        self.assertTrue(str(req.call_args.args[1]).startswith("/internal/chat-file/"))

    def test_fetch_chat_file_rejects_bad_key(self) -> None:
        with patch.object(chat, "_relay_request") as req:
            self.assertIsNone(chat.fetch_chat_file("bad key!"))
        req.assert_not_called()

    def test_text_file_is_added_to_prompt(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = messages
            return OK("The deadline is Friday.")

        attachment = {"kind": "text", "name": "notes.txt", "mime": "text/plain", "text": "Project deadline is Friday."}
        with (
            patch.object(chat, "fetch_chat_image", return_value=None),
            patch.object(chat, "fetch_chat_file", return_value=attachment),
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("When is the deadline?", upload_key="chat-file-abc12345", memories=[])
        self.assertTrue(result["ok"])
        prompt = str(captured["messages"][-1]["content"])
        self.assertIn("Project deadline is Friday.", prompt)
        self.assertIn("notes.txt", prompt)
        self.assertIn("Attached file:", prompt)

    def test_file_only_message_gets_default_prompt(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = messages
            return OK("It says hello.")

        attachment = {"kind": "text", "name": "a.txt", "mime": "text/plain", "text": "hello"}
        with (
            patch.object(chat, "fetch_chat_image", return_value=None),
            patch.object(chat, "fetch_chat_file", return_value=attachment),
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("", upload_key="chat-file-abc12345", memories=[])
        self.assertTrue(result["ok"])
        prompt = str(captured["messages"][-1]["content"])
        self.assertIn("Read this file", prompt)
        self.assertIn("hello", prompt)

    def test_pdf_file_is_sent_as_document(self) -> None:
        captured: dict = {}

        def fake_call(messages, system=None, max_tokens=None, timeout=60):
            captured["messages"] = messages
            return OK("The PDF says hello.")

        attachment = {"kind": "pdf", "name": "report.pdf", "mime": "application/pdf", "data": "JVBERi0xLjQ="}
        with (
            patch.object(chat, "fetch_chat_image", return_value=None),
            patch.object(chat, "fetch_chat_file", return_value=attachment),
            patch.object(chat, "_call_model", side_effect=fake_call),
            patch.object(chat, "save_memories"),
        ):
            result = chat.answer("Summarize this PDF", upload_key="chat-file-abc12345", memories=[])
        self.assertTrue(result["ok"])
        content = captured["messages"][-1]["content"]
        self.assertIsInstance(content, list)
        doc_parts = [p for p in content if p.get("type") == "image"]
        self.assertEqual(len(doc_parts), 1)
        self.assertEqual(doc_parts[0]["mime"], "application/pdf")
        self.assertEqual(doc_parts[0]["data"], "JVBERi0xLjQ=")
        text_part = [p for p in content if p.get("type") == "text"][0]["text"]
        self.assertIn("report.pdf", text_part)

    def test_gemini_accepts_pdf_inline_data(self) -> None:
        captured: dict = {}

        def fake_post(url, headers, body, timeout=60):
            captured["body"] = body
            return {"candidates": [{"content": {"parts": [{"text": "OK"}]}}], "usageMetadata": {"totalTokenCount": 4}}

        messages = [{"role": "user", "content": [
            {"type": "text", "text": "Read this"},
            {"type": "image", "mime": "application/pdf", "data": "JVBERi0xLjQ="},
        ]}]
        with patch.object(chat, "_post_json", side_effect=fake_post):
            text, _tokens = chat._ask_gemini_messages("k", "gemini-2.5-flash", messages)
        self.assertEqual(text, "OK")
        inline = captured["body"]["contents"][0]["parts"][1]["inline_data"]
        self.assertEqual(inline["mime_type"], "application/pdf")
        self.assertEqual(inline["data"], "JVBERi0xLjQ=")


if __name__ == "__main__":
    unittest.main()
