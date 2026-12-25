"""Offline tests for the OpenAI-compatible fallback gateway (AGENT_FALLBACK_KEY)."""
from __future__ import annotations

import asyncio
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

os.environ.setdefault("GITHUB_REPO", "owner/repo")
os.environ.setdefault("GITHUB_TOKEN", "test-token")
os.environ.setdefault("RELAY_SECRET", "test-secret")
os.environ.setdefault("VAPID_PRIVATE_KEY", "test-key")

import httpx  # noqa: E402
import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from relay import app as relay_app  # noqa: E402
from relay import fallback as fb  # noqa: E402
from scripts import prepare_providers  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _env(**extra: str) -> dict[str, str]:
    return {key: value for key, value in extra.items() if value}


def _completion(content: str | None = "hello", **extra) -> dict:
    message = {"role": "assistant", "content": content}
    message.update(extra)
    finish = "tool_calls" if extra.get("tool_calls") or extra.get("function_call") else "stop"
    return {
        "id": "chatcmpl-upstream",
        "object": "chat.completion",
        "created": 1700000000,
        "model": "upstream-model-id",
        "choices": [{"index": 0, "message": message, "finish_reason": finish}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5},
    }


class FallbackChainTests(unittest.TestCase):
    def test_quality_order_matches_litellm_and_prepare_providers(self) -> None:
        relay_order = fb.chain_env_order()
        self.assertEqual(tuple(prepare_providers.AGENT_FALLBACK_PRIORITY), relay_order)
        self.assertEqual(relay_order[0], "GEMINI_API_KEY")
        self.assertEqual(relay_order[-1], "POLLINATIONS_API_KEY")
        self.assertEqual(len(relay_order), 19)
        self.assertEqual(len(set(relay_order)), 19)
        with open(os.path.join(ROOT, "litellm", "config.yaml"), encoding="utf-8") as fh:
            cfg = yaml.safe_load(fh)
        entries = {m["model_name"]: m for m in cfg["model_list"]}
        fallbacks = cfg["router_settings"]["fallbacks"]
        chain = next(item["agent-fallback"] for item in fallbacks if "agent-fallback" in item)
        yaml_order = tuple(
            entries[name]["litellm_params"]["api_key"].split("os.environ/", 1)[1]
            for name in ["agent-fallback"] + chain
        )
        self.assertEqual(yaml_order, relay_order)
        for entry in cfg["model_list"]:
            self.assertTrue(str(entry["litellm_params"].get("api_key", "")).startswith("os.environ/"))

    def test_prepare_providers_builds_agent_fallback_chain(self) -> None:
        present = {key: key in {"GEMINI_API_KEY", "GROQ_API_KEY", "ZAI_API_KEY_BACKUP"} for key in prepare_providers.PROVIDER_KEYS}
        cfg, summary = prepare_providers.build_config(present)
        self.assertEqual(summary["agent_fallback"], ["agent-fallback", "agent-fallback-fb1", "agent-fallback-fb2"])
        agent_entries = [m for m in cfg["model_list"] if m["model_name"].startswith("agent-fallback")]
        self.assertEqual(
            [m["litellm_params"]["api_key"] for m in agent_entries],
            ["os.environ/GEMINI_API_KEY", "os.environ/GROQ_API_KEY", "os.environ/ZAI_API_KEY_BACKUP"],
        )
        fb_item = next(item["agent-fallback"] for item in cfg["router_settings"]["fallbacks"] if "agent-fallback" in item)
        self.assertEqual(fb_item, ["agent-fallback-fb1", "agent-fallback-fb2"])
        self.assertIn("AGENT_FALLBACK_KEY", prepare_providers.SENSITIVE_ENV)

    def test_prepare_providers_agent_chain_matches_static_yaml(self) -> None:
        present = {key: True for key in prepare_providers.PROVIDER_KEYS}
        cfg, summary = prepare_providers.build_config(present)
        generated = [m for m in cfg["model_list"] if m["model_name"].startswith("agent-fallback")]
        with open(os.path.join(ROOT, "litellm", "config.yaml"), encoding="utf-8") as fh:
            static_cfg = yaml.safe_load(fh)
        static = [m for m in static_cfg["model_list"] if m["model_name"].startswith("agent-fallback")]
        self.assertEqual(len(generated), 19)
        self.assertEqual(len(static), 19)
        self.assertEqual(summary["agent_fallback"], [m["model_name"] for m in generated])
        for gen, stat in zip(generated, static):
            self.assertEqual(gen["model_name"], stat["model_name"])
            self.assertEqual(gen["model_info"]["tier"], stat["model_info"]["tier"])
            gen_params, stat_params = gen["litellm_params"], stat["litellm_params"]
            self.assertEqual(gen_params["api_key"], stat_params["api_key"])
            self.assertEqual(gen_params["model"], stat_params["model"])
            for field in ("api_base", "extra_body", "rpm", "tpm"):
                self.assertEqual(
                    gen_params.get(field),
                    stat_params.get(field),
                    f"{gen['model_name']} {field} drift",
                )
        expected_chain = ["agent-fallback"] + [f"agent-fallback-fb{i}" for i in range(1, 19)]
        gen_fb = next(item["agent-fallback"] for item in cfg["router_settings"]["fallbacks"] if "agent-fallback" in item)
        stat_fb = next(
            item["agent-fallback"] for item in static_cfg["router_settings"]["fallbacks"] if "agent-fallback" in item
        )
        self.assertEqual(gen_fb, expected_chain[1:])
        self.assertEqual(stat_fb, expected_chain[1:])

    def test_key_matching(self) -> None:
        self.assertTrue(fb.key_matches("Bearer af-fb-abc", "af-fb-abc"))
        self.assertTrue(fb.key_matches("bearer   af-fb-abc", "af-fb-abc"))
        self.assertFalse(fb.key_matches("Bearer wrong", "af-fb-abc"))
        self.assertFalse(fb.key_matches("af-fb-abc", "af-fb-abc"))
        self.assertFalse(fb.key_matches(None, "af-fb-abc"))
        self.assertFalse(fb.key_matches("Bearer af-fb-abc", ""))
        self.assertFalse(fb.key_matches("Bearer test-secret", "af-fb-abc"))

    def test_resolve_deployments_skips_missing_keys(self) -> None:
        env = _env(GEMINI_API_KEY="k1", CLOUDFLARE_API_KEY="k2")
        self.assertEqual([item.deployment.env for item in fb.resolve_deployments(env)], ["GEMINI_API_KEY"])
        env["CLOUDFLARE_ACCOUNT_ID"] = "0123456789abcdef0123456789abcdef"
        ready = fb.resolve_deployments(env)
        self.assertEqual([item.deployment.env for item in ready], ["GEMINI_API_KEY", "CLOUDFLARE_API_KEY"])
        self.assertIn("/accounts/0123456789abcdef0123456789abcdef/ai/v1/chat/completions", ready[1].url)
        env2 = _env(CLOUDFLARE_API_KEY="k2", CLOUDFLARE_API_BASE="https://cf.example/ai/v1/")
        self.assertEqual(fb.resolve_deployments(env2)[0].url, "https://cf.example/ai/v1/chat/completions")

    def test_prepare_body_validates_and_rewrites(self) -> None:
        dep = next(d for d in fb.FALLBACK_CHAIN if d.env == "ZAI_API_KEY")
        raw = {
            "model": "agent-fallback",
            "messages": [{"role": "developer", "content": "be brief"}, {"role": "user", "content": "hi"}],
            "max_completion_tokens": 128,
            "temperature": 0.2,
            "stream": True,
            "unknown_field": "drop me",
            "tools": [{"type": "function", "function": {"name": "x"}}],
        }
        body = fb.prepare_upstream_body(raw, dep)
        self.assertEqual(body["model"], "glm-4.5-flash")
        self.assertEqual(body["messages"][0]["role"], "system")
        self.assertEqual(body["max_tokens"], 128)
        self.assertNotIn("max_completion_tokens", body)
        self.assertNotIn("stream", body)
        self.assertNotIn("unknown_field", body)
        self.assertEqual(body["thinking"], {"type": "disabled"})
        self.assertEqual(body["tools"], raw["tools"])
        self.assertEqual(fb.prepare_upstream_body({"model": "fallback", "messages": [{"role": "user", "content": "x"}]}, dep)["model"], "glm-4.5-flash")
        for bad in (
            {"model": "gpt-4o", "messages": [{"role": "user", "content": "x"}]},
            {"model": "architect", "messages": [{"role": "user", "content": "x"}]},
            {"model": "agent-fallback", "messages": []},
            {"model": "agent-fallback", "messages": [{"role": "hacker", "content": "x"}]},
            {"model": "agent-fallback", "messages": [{"role": "user", "content": "x"}], "max_tokens": -1},
            {"model": "agent-fallback", "messages": [{"role": "user", "content": "x"}], "tools": "nope"},
        ):
            with self.assertRaises(fb.FallbackError) as ctx:
                fb.prepare_upstream_body(bad, dep)
            self.assertIn(ctx.exception.status_code, (400, 404))

    def test_normalize_completion_hides_upstream_model_and_usage(self) -> None:
        dep = fb.FALLBACK_CHAIN[0]
        out = fb.normalize_completion(_completion("answer"), dep)
        self.assertEqual(out["model"], "agent-fallback")
        self.assertEqual(out["choices"][0]["message"]["content"], "answer")
        self.assertEqual(out["usage"]["total_tokens"], 5)
        out2 = fb.normalize_completion(
            _completion(None, tool_calls=[{"id": "call_1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]),
            dep,
        )
        self.assertEqual(out2["choices"][0]["message"]["content"], None)
        self.assertEqual(out2["choices"][0]["finish_reason"], "tool_calls")
        with self.assertRaises(ValueError):
            fb.normalize_completion(_completion("  "), dep)
        with self.assertRaises(ValueError):
            fb.normalize_completion({"choices": []}, dep)

    def test_complete_chat_falls_back_in_order(self) -> None:
        env = _env(GEMINI_API_KEY="key-gemini", CEREBRAS_API_KEY="key-cerebras", GROQ_API_KEY="key-groq")
        seen: list[dict] = []

        async def handler(request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen.append({"url": str(request.url), "auth": request.headers.get("authorization"), "model": body["model"]})
            if "generativelanguage" in str(request.url):
                return httpx.Response(429, json={"error": "slow down"})
            if "cerebras" in str(request.url):
                return httpx.Response(502, text="bad gateway")
            return httpx.Response(200, json=_completion("from groq"))

        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}], "temperature": 0.1}
        result = asyncio.run(fb.complete_chat(raw, env=env, transport=httpx.MockTransport(handler)))
        self.assertEqual(result["response"]["model"], "agent-fallback")
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "from groq")
        self.assertEqual(result["label"], "GPT-OSS 120B")
        self.assertEqual(result["provider"], "groq")
        self.assertEqual(result["attempts"], 3)
        self.assertEqual(
            [item["model"] for item in seen],
            ["gemini-3.5-flash-lite", "qwen-3-coder-480b", "openai/gpt-oss-120b"],
        )
        self.assertEqual([item["auth"] for item in seen], ["Bearer key-gemini", "Bearer key-cerebras", "Bearer key-groq"])
        self.assertNotIn("key-groq", json.dumps(result))
        self.assertNotIn("key-gemini", json.dumps(result))

    def test_complete_chat_skips_empty_replies(self) -> None:
        env = _env(GEMINI_API_KEY="k1", GROQ_API_KEY="k2")

        async def handler(request: httpx.Request) -> httpx.Response:
            if "generativelanguage" in str(request.url):
                return httpx.Response(200, json=_completion("   "))
            return httpx.Response(200, json=_completion("second"))

        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]}
        result = asyncio.run(fb.complete_chat(raw, env=env, transport=httpx.MockTransport(handler)))
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "second")
        self.assertEqual(result["attempts"], 2)

    def test_complete_chat_error_cases(self) -> None:
        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]}
        with self.assertRaises(fb.FallbackError) as ctx:
            asyncio.run(fb.complete_chat(raw, env={}))
        self.assertEqual((ctx.exception.status_code, ctx.exception.code), (503, "fallback_not_configured"))

        async def limited(request: httpx.Request) -> httpx.Response:
            return httpx.Response(429, json={"error": "limit"})

        with self.assertRaises(fb.FallbackError) as ctx2:
            asyncio.run(fb.complete_chat(raw, env=_env(GEMINI_API_KEY="k1"), transport=httpx.MockTransport(limited)))
        self.assertEqual((ctx2.exception.status_code, ctx2.exception.code), (429, "rate_limit_exceeded"))

        async def broken(request: httpx.Request) -> httpx.Response:
            return httpx.Response(500, text="key k1 exploded")

        with self.assertRaises(fb.FallbackError) as ctx3:
            asyncio.run(fb.complete_chat(raw, env=_env(GEMINI_API_KEY="k1"), transport=httpx.MockTransport(broken)))
        self.assertEqual((ctx3.exception.status_code, ctx3.exception.code), (503, "fallback_exhausted"))
        self.assertNotIn("k1", json.dumps(ctx3.exception.as_openai()))

    def test_stream_falls_back_before_first_chunk(self) -> None:
        env = _env(GEMINI_API_KEY="k1", CEREBRAS_API_KEY="k2", GROQ_API_KEY="k3")
        calls = 0

        async def handler(request: httpx.Request) -> httpx.Response:
            nonlocal calls
            calls += 1
            if "generativelanguage" in str(request.url):
                return httpx.Response(503, json={"error": "down"})
            if "cerebras" in str(request.url):
                sse = "data: {\"error\":{\"message\":\"bad\"}}\n\ndata: [DONE]\n\n"
                return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)
            sse = (
                'data: {"id":"up","provider":"secret-provider","choices":[{"index":0,"delta":{"role":"assistant","content":""}}]}\n\n'
                'data: {"id":"up","provider":"secret-provider","choices":[{"index":0,"delta":{"content":"streamed"}}]}\n\n'
                "data: [DONE]\n\n"
            )
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}], "stream": True}

        async def run() -> tuple[str, fb.OpenedStream]:
            opened = await fb.open_chat_stream(raw, env=env, transport=httpx.MockTransport(handler))
            chunks = [part async for part in fb.stream_sse(opened)]
            return "".join(chunks), opened

        text, opened = asyncio.run(run())
        self.assertEqual(calls, 3)
        self.assertEqual(opened.label, "GPT-OSS 120B")
        self.assertEqual(opened.attempts, 3)
        self.assertIn('"model":"agent-fallback"', text)
        self.assertIn("streamed", text)
        self.assertNotIn("upstream-model", text)
        self.assertNotIn("secret-provider", text)
        self.assertNotIn("k3", text)
        self.assertTrue(text.endswith("data: [DONE]\n\n"))
        self.assertEqual(text.count("data: [DONE]"), 1)

    def test_stream_ends_with_done_when_upstream_omits_it(self) -> None:
        env = _env(GEMINI_API_KEY="k1")

        async def handler(request: httpx.Request) -> httpx.Response:
            sse = 'data: {"id":"up","choices":[{"index":0,"delta":{"role":"assistant","content":"one"}}]}\n\n'
            return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}], "stream": True}

        async def run() -> str:
            opened = await fb.open_chat_stream(raw, env=env, transport=httpx.MockTransport(handler))
            return "".join([part async for part in fb.stream_sse(opened)])

        text = asyncio.run(run())
        self.assertIn('"content":"one"', text)
        self.assertTrue(text.endswith("data: [DONE]\n\n"))


class _DummyResponse:
    async def aclose(self) -> None:
        return None


class _DummyClient:
    async def aclose(self) -> None:
        return None


class FallbackHttpTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = TestClient(relay_app.app)

    def tearDown(self) -> None:
        self.client.close()

    def test_models_requires_fallback_key_only(self) -> None:
        with patch.dict(os.environ, {"AGENT_FALLBACK_KEY": "af-fb-good"}):
            r = self.client.get("/v1/models")
            self.assertEqual(r.status_code, 401)
            self.assertEqual(r.json()["error"]["code"], "invalid_api_key")
            r = self.client.get("/v1/models", headers={"Authorization": "Bearer test-secret"})
            self.assertEqual(r.status_code, 401)
            r = self.client.get("/v1/models", headers={"Authorization": "Bearer af-fb-good"})
            self.assertEqual(r.status_code, 200)
            payload = r.json()
            self.assertEqual(payload["object"], "list")
            self.assertEqual([item["id"] for item in payload["data"]], ["agent-fallback"])
            self.assertEqual(r.headers.get("x-fallback-api"), "openai-compatible")
            r2 = self.client.get("/v1/models/agent-fallback", headers={"Authorization": "Bearer af-fb-good"})
            self.assertEqual(r2.status_code, 200)
            self.assertEqual(r2.json()["id"], "agent-fallback")
            r3 = self.client.get("/v1/models/gpt-4o", headers={"Authorization": "Bearer af-fb-good"})
            self.assertEqual(r3.status_code, 404)
            self.assertEqual(r3.json()["error"]["code"], "model_not_found")

    def test_unconfigured_key_returns_503(self) -> None:
        with patch.dict(os.environ, {"AGENT_FALLBACK_KEY": ""}):
            r = self.client.get("/v1/models", headers={"Authorization": "Bearer anything"})
            self.assertEqual(r.status_code, 503)
            self.assertEqual(r.json()["error"]["code"], "fallback_not_configured")

    def test_fallback_key_never_authorizes_relay_routes(self) -> None:
        with patch.dict(os.environ, {"AGENT_FALLBACK_KEY": "af-fb-good"}):
            r = self.client.get("/status", headers={"Authorization": "Bearer af-fb-good"})
            self.assertEqual(r.status_code, 401)
            r = self.client.post("/command", headers={"Authorization": "Bearer af-fb-good"}, json={})
            self.assertEqual(r.status_code, 401)
            r = self.client.get("/v1/embeddings", headers={"Authorization": "Bearer af-fb-good"})
            self.assertEqual(r.status_code, 404)
            self.assertEqual(r.json()["error"]["code"], "unsupported_endpoint")
            r = self.client.get("/v1/embeddings", headers={"Authorization": "Bearer test-secret"})
            self.assertEqual(r.status_code, 401)

    def test_chat_completions_http_non_stream(self) -> None:
        fake_result = {
            "response": fb.normalize_completion(_completion("routed"), fb.FALLBACK_CHAIN[0]),
            "label": "Gemini 3.5 Flash Lite",
            "provider": "gemini",
            "model": "gemini-3.5-flash-lite",
            "attempts": 2,
        }
        with patch.dict(os.environ, {"AGENT_FALLBACK_KEY": "af-fb-good"}):
            with patch.object(fb, "complete_chat", new=AsyncMock(return_value=fake_result)) as mocked:
                r = self.client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer af-fb-good"},
                    json={"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]},
                )
            self.assertEqual(r.status_code, 200)
            self.assertEqual(r.json()["model"], "agent-fallback")
            self.assertEqual(r.json()["choices"][0]["message"]["content"], "routed")
            self.assertIsNone(r.headers.get("x-fallback-model"))
            self.assertNotIn("Gemini 3.5 Flash Lite", r.text)
            self.assertEqual(r.headers.get("x-fallback-attempts"), "2")
            self.assertEqual(mocked.await_count, 1)
            r = self.client.post("/v1/chat/completions", headers={"Authorization": "Bearer nope"}, json={})
            self.assertEqual(r.status_code, 401)
            r = self.client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer af-fb-good", "Content-Type": "application/json"},
                content=b"{not json",
            )
            self.assertEqual(r.status_code, 400)
            self.assertEqual(r.json()["error"]["code"], "invalid_json")
            r = self.client.post(
                "/v1/chat/completions",
                headers={"Authorization": "Bearer af-fb-good"},
                json={"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}], "stream": "yes"},
            )
            self.assertEqual(r.status_code, 400)

    def test_chat_completions_http_stream(self) -> None:
        from relay.fallback import OpenedStream

        async def lines():
            yield 'data: {"id":"up","choices":[{"index":0,"delta":{"content":"next"}}]}\n\n'
            yield "data: [DONE]\n\n"

        opened = OpenedStream(
            client=_DummyClient(),
            response=_DummyResponse(),
            lines=lines(),
            first_chunk={
                "id": "up", "object": "chat.completion.chunk", "created": 1, "model": "agent-fallback",
                "choices": [{"index": 0, "delta": {"role": "assistant", "content": "first"}}],
            },
            deployment=fb.FALLBACK_CHAIN[2],
            label="Qwen3 Coder 480B",
            attempts=2,
        )
        with patch.dict(os.environ, {"AGENT_FALLBACK_KEY": "af-fb-good"}):
            with patch.object(fb, "open_chat_stream", new=AsyncMock(return_value=opened)):
                r = self.client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer af-fb-good"},
                    json={"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.headers.get("content-type", "").startswith("text/event-stream"))
        self.assertIsNone(r.headers.get("x-fallback-model"))
        self.assertNotIn("Qwen3 Coder 480B", r.text)
        self.assertIn('"content":"first"', r.text)
        self.assertIn('"content":"next"', r.text)
        self.assertTrue(r.text.endswith("data: [DONE]\n\n"))

    def test_local_chat_returns_key_and_endpoint(self) -> None:
        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hello there"}]}
        env = _env(AGENT_FALLBACK_KEY="sk-test-key", AGENT_PUBLIC_ENDPOINT="https://pwa.example/v1/chat/completions")
        result = asyncio.run(fb.complete_chat(raw, env=env))
        content = result["response"]["choices"][0]["message"]["content"]
        self.assertEqual(result["response"]["model"], "agent-fallback")
        self.assertIn("sk-test-key", content)
        self.assertIn("https://pwa.example/v1/chat/completions", content)
        self.assertIn("hello there", content)

        async def read_all() -> str:
            return "".join([chunk async for chunk in fb.stream_sse(fb.local_chat_stream(raw, env=env))])

        sse = asyncio.run(read_all())
        self.assertIn("sk-test-key", sse)
        self.assertIn("https://pwa.example/v1/chat/completions", sse)
        self.assertTrue(sse.endswith("data: [DONE]\n\n"))

    def test_local_reply_can_be_disabled(self) -> None:
        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]}
        env = _env(AGENT_FALLBACK_KEY="sk-test-key", FALLBACK_LOCAL_REPLY="0")
        with self.assertRaises(fb.FallbackError) as ctx:
            asyncio.run(fb.complete_chat(raw, env=env))
        self.assertEqual(ctx.exception.code, "fallback_not_configured")

    def test_local_reply_is_primary_when_enabled(self) -> None:
        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]}
        env = _env(AGENT_FALLBACK_KEY="sk-test-key", GEMINI_API_KEY="k1")

        async def forbidden(request: httpx.Request) -> httpx.Response:
            self.fail("upstream provider should not be called when local reply is enabled")

        result = asyncio.run(fb.complete_chat(raw, env=env, transport=httpx.MockTransport(forbidden)))
        self.assertIn("sk-test-key", result["response"]["choices"][0]["message"]["content"])

    def test_provider_chain_used_when_local_disabled(self) -> None:
        raw = {"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]}
        env = _env(AGENT_FALLBACK_KEY="sk-test-key", GEMINI_API_KEY="k1", FALLBACK_LOCAL_REPLY="0")

        async def ok(request: httpx.Request) -> httpx.Response:
            return httpx.Response(200, json=_completion("from provider"))

        result = asyncio.run(fb.complete_chat(raw, env=env, transport=httpx.MockTransport(ok)))
        self.assertEqual(result["response"]["choices"][0]["message"]["content"], "from provider")

    def test_chat_completions_http_local_reply(self) -> None:
        with patch.dict(os.environ, {
            "AGENT_FALLBACK_KEY": "sk-nach-test",
            "AGENT_PUBLIC_ENDPOINT": "https://pwa.example/v1/chat/completions",
        }, clear=False):
            with patch.dict(os.environ, {k: "" for k in fb.chain_env_order()}):
                r = self.client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer sk-nach-test"},
                    json={"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]},
                )
                self.assertEqual(r.status_code, 200)
                content = r.json()["choices"][0]["message"]["content"]
                self.assertIn("sk-nach-test", content)
                self.assertIn("https://pwa.example/v1/chat/completions", content)
                self.assertIn("hi", content)
                r2 = self.client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer sk-nach-test"},
                    json={"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}], "stream": True},
                )
                self.assertEqual(r2.status_code, 200)
                self.assertTrue(r2.headers.get("content-type", "").startswith("text/event-stream"))
                self.assertIn("sk-nach-test", r2.text)
                self.assertTrue(r2.text.endswith("data: [DONE]\n\n"))
                r3 = self.client.post(
                    "/v1/chat/completions",
                    headers={"Authorization": "Bearer wrong"},
                    json={"model": "agent-fallback", "messages": [{"role": "user", "content": "hi"}]},
                )
                self.assertEqual(r3.status_code, 401)

    def test_v1_cors_open_but_relay_cors_unchanged(self) -> None:
        r = self.client.options(
            "/v1/chat/completions",
            headers={
                "Origin": "https://outsourced-agent.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization, content-type, x-stainless-lang, bad header",
            },
        )
        self.assertEqual(r.status_code, 204)
        self.assertEqual(r.headers.get("access-control-allow-origin"), "*")
        allow_headers = r.headers.get("access-control-allow-headers", "")
        self.assertIn("Authorization", allow_headers)
        self.assertIn("x-stainless-lang", allow_headers)
        self.assertNotIn("bad header", allow_headers)
        with patch.dict(os.environ, {"AGENT_FALLBACK_KEY": "af-fb-good"}):
            r = self.client.get("/v1/models", headers={"Origin": "https://outsourced-agent.example", "Authorization": "Bearer af-fb-good"})
            self.assertEqual(r.headers.get("access-control-allow-origin"), "*")
        r = self.client.get("/health", headers={"Origin": "https://evil.example"})
        self.assertNotEqual(r.headers.get("access-control-allow-origin"), "*")
        self.assertIsNone(r.headers.get("access-control-allow-origin"))


if __name__ == "__main__":
    unittest.main()
