import asyncio
import json
import unittest

from upstream import build_completion_artifact
from render import (
    anthropic_stream_from_artifact,
    openai_stream_from_artifact,
    render_anthropic_json_from_artifact,
    render_openai_json_from_artifact,
)
from response_cache import CacheConfig, ResponseCacheService


class ResponseCacheServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.cache = ResponseCacheService(
            CacheConfig(
                enabled=True,
                ttl_secs=30,
                tool_ttl_secs=10,
                max_entry_bytes=1024 * 1024,
                memory_max_items=8,
                redis_url=None,
                redis_prefix="test:p5js2api",
            )
        )

    async def test_cache_key_is_stable_for_same_messages(self):
        messages = [
            {"role": "system", "content": "s"},
            {"role": "user", "content": "hello"},
        ]
        key1 = self.cache.build_key(
            protocol_family="anthropic",
            resolved_model="claude-sonnet-4-5",
            upstream_messages=messages,
            auth_scope="anon",
            has_tools=False,
        )
        key2 = self.cache.build_key(
            protocol_family="anthropic",
            resolved_model="claude-sonnet-4-5",
            upstream_messages=messages,
            auth_scope="anon",
            has_tools=False,
        )
        self.assertEqual(key1, key2)

    async def test_memory_cache_round_trip(self):
        artifact = build_completion_artifact(
            raw_text="hello world",
            model_id="claude-sonnet-4-5",
            usage={"input_tokens": 10, "output_tokens": 5},
            stop_reason="end_turn",
        )
        key = "test-key"
        stored = await self.cache.set(key, artifact, ttl_secs=5)
        self.assertTrue(stored)

        lookup = await self.cache.get(key)
        self.assertIsNotNone(lookup.artifact)
        assert lookup.artifact is not None
        self.assertEqual(lookup.artifact.raw_text, "hello world")
        self.assertEqual(lookup.source, "memory")

    async def test_oversize_entry_is_skipped_without_truncation(self):
        tiny_cache = ResponseCacheService(
            CacheConfig(
                enabled=True,
                ttl_secs=30,
                tool_ttl_secs=10,
                max_entry_bytes=32,
                memory_max_items=8,
                redis_url=None,
                redis_prefix="test:p5js2api",
            )
        )
        artifact = build_completion_artifact(
            raw_text="x" * 1024,
            model_id="claude-sonnet-4-5",
            usage={"input_tokens": 10, "output_tokens": 5},
            stop_reason="end_turn",
        )
        stored = await tiny_cache.set("too-big", artifact, ttl_secs=5)
        self.assertFalse(stored)
        health = tiny_cache.describe()
        self.assertEqual(health["oversize_skips"], 1)

    async def test_inflight_registry_shares_result(self):
        artifact = build_completion_artifact(
            raw_text="shared",
            model_id="claude-sonnet-4-5",
            usage={"input_tokens": 1, "output_tokens": 1},
            stop_reason="end_turn",
        )
        leader, future1 = await self.cache.inflight.start("same")
        follower, future2 = await self.cache.inflight.start("same")
        self.assertTrue(leader)
        self.assertFalse(follower)
        self.assertIs(future1, future2)

        await self.cache.inflight.resolve("same", artifact)
        resolved = await future2
        self.assertEqual(resolved.raw_text, "shared")

    async def test_bypass_detection(self):
        self.assertTrue(self.cache.should_bypass({"X-Proxy-Cache": "bypass"}))
        self.assertTrue(self.cache.should_bypass({"Cache-Control": "no-cache"}))
        self.assertFalse(self.cache.should_bypass({"X-Proxy-Cache": "on"}))

    async def test_backend_name_matches_actual_backend(self):
        self.assertEqual(self.cache.backend_name, "memory")
        self.assertFalse(self.cache.describe()["redis_available"])


class ArtifactRenderingTests(unittest.TestCase):
    def test_render_anthropic_with_tool_calls(self):
        raw_text = (
            "Here you go\n"
            "<function_calls>\n"
            "<invoke name=\"search\">\n"
            "<parameter name=\"q\">cats</parameter>\n"
            "</invoke>\n"
            "</function_calls>"
        )
        artifact = build_completion_artifact(
            raw_text=raw_text,
            model_id="claude-sonnet-4-5",
            usage={"input_tokens": 12, "output_tokens": 8},
            stop_reason="end_turn",
        )
        rendered = render_anthropic_json_from_artifact(artifact, has_tools=True)
        self.assertEqual(rendered["stop_reason"], "tool_use")
        self.assertEqual(rendered["content"][0]["type"], "text")
        self.assertEqual(rendered["content"][1]["type"], "tool_use")
        self.assertEqual(rendered["content"][1]["name"], "search")

    def test_render_openai_usage(self):
        artifact = build_completion_artifact(
            raw_text="plain answer",
            model_id="claude-haiku-4-5",
            usage={"input_tokens": 7, "output_tokens": 3},
            stop_reason="end_turn",
        )
        rendered = render_openai_json_from_artifact(artifact, has_tools=False)
        self.assertEqual(rendered["model"], "claude-haiku-4-5")
        self.assertEqual(rendered["choices"][0]["message"]["content"], "plain answer")
        self.assertEqual(rendered["usage"]["total_tokens"], 10)


class StreamRenderingTests(unittest.IsolatedAsyncioTestCase):
    async def _collect_bytes(self, agen):
        chunks = []
        async for chunk in agen:
            chunks.append(chunk)
        return b"".join(chunks).decode("utf-8")

    def _extract_openai_stream_text(self, body: str) -> tuple[str, str | None]:
        parts = []
        finish_reason = None
        for line in body.splitlines():
            if not line.startswith("data: "):
                continue
            payload = line[6:]
            if payload == "[DONE]":
                continue
            obj = json.loads(payload)
            choice = obj["choices"][0]
            delta = choice.get("delta", {})
            if "content" in delta and delta["content"]:
                parts.append(delta["content"])
            if choice.get("finish_reason") is not None:
                finish_reason = choice["finish_reason"]
        return "".join(parts), finish_reason

    def _extract_anthropic_stream_text(self, body: str) -> tuple[str, str | None]:
        parts = []
        stop_reason = None
        event_name = None
        for line in body.splitlines():
            if line.startswith("event: "):
                event_name = line[7:]
                continue
            if not line.startswith("data: "):
                continue
            payload = line[6:]
            if payload == "[DONE]":
                continue
            obj = json.loads(payload)
            if event_name == "content_block_delta":
                delta = obj.get("delta", {})
                if delta.get("type") == "text_delta":
                    parts.append(delta.get("text", ""))
            elif event_name == "message_delta":
                stop_reason = obj.get("delta", {}).get("stop_reason")
        return "".join(parts), stop_reason

    async def test_anthropic_stream_long_text_not_truncated(self):
        long_text = "alpha-" * 600
        artifact = build_completion_artifact(
            raw_text=long_text,
            model_id="claude-sonnet-4-5",
            usage={"input_tokens": 100, "output_tokens": 200},
            stop_reason="end_turn",
        )
        body = await self._collect_bytes(anthropic_stream_from_artifact(artifact, has_tools=False))
        rendered_text, stop_reason = self._extract_anthropic_stream_text(body)
        self.assertEqual(rendered_text, long_text)
        self.assertEqual(stop_reason, "end_turn")
        self.assertIn("data: [DONE]", body)

    async def test_openai_stream_long_text_not_truncated(self):
        long_text = "beta-" * 700
        artifact = build_completion_artifact(
            raw_text=long_text,
            model_id="claude-haiku-4-5",
            usage={"input_tokens": 80, "output_tokens": 180},
            stop_reason="end_turn",
        )
        body = await self._collect_bytes(openai_stream_from_artifact(artifact, has_tools=False))
        rendered_text, finish_reason = self._extract_openai_stream_text(body)
        self.assertEqual(rendered_text, long_text)
        self.assertEqual(finish_reason, "stop")
        self.assertIn("data: [DONE]", body)

    async def test_openai_stream_tool_block_survives_chunk_boundaries(self):
        raw_text = (
            ("intro " * 80)
            + "<function_calls>\n"
            + "<invoke name=\"search\">\n"
            + "<parameter name=\"q\">"
            + ("keyword-" * 50)
            + "</parameter>\n"
            + "</invoke>\n"
            + "</function_calls>"
        )
        artifact = build_completion_artifact(
            raw_text=raw_text,
            model_id="claude-haiku-4-5",
            usage={"input_tokens": 50, "output_tokens": 90},
            stop_reason="tool_use",
        )
        body = await self._collect_bytes(openai_stream_from_artifact(artifact, has_tools=True))
        self.assertIn('"tool_calls"', body)
        self.assertIn('"name": "search"', body)
        self.assertIn("keyword-keyword-keyword", body)
        self.assertIn('"finish_reason": "tool_calls"', body)


if __name__ == "__main__":
    unittest.main()
