from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import types
import unittest
from unittest.mock import patch

from starlette.requests import Request
from fastapi import HTTPException

# Provide a minimal patchright stub so helper tests can import API modules
# without requiring browser automation dependencies.
if "patchright" not in sys.modules and importlib.util.find_spec("patchright.async_api") is None:
    patchright_mod = types.ModuleType("patchright")
    async_api_mod = types.ModuleType("patchright.async_api")
    async_api_mod.Page = object
    async_api_mod.BrowserContext = object
    async_api_mod.Playwright = object
    async_api_mod.Frame = object
    async_api_mod.Request = object
    async_api_mod.Response = object

    async def _fake_async_playwright():
        return None

    async_api_mod.async_playwright = _fake_async_playwright
    sys.modules["patchright"] = patchright_mod
    sys.modules["patchright.async_api"] = async_api_mod

    impl_mod = types.ModuleType("patchright._impl")
    errors_mod = types.ModuleType("patchright._impl._errors")

    class TargetClosedError(Exception):
        pass

    errors_mod.TargetClosedError = TargetClosedError
    sys.modules["patchright._impl"] = impl_mod
    sys.modules["patchright._impl._errors"] = errors_mod

if "playwright_stealth" not in sys.modules and importlib.util.find_spec("playwright_stealth") is None:
    playwright_stealth_mod = types.ModuleType("playwright_stealth")

    class _FakeStealth:
        script_payload = ""

    playwright_stealth_mod.Stealth = _FakeStealth
    sys.modules["playwright_stealth"] = playwright_stealth_mod

from src.api.openai_routes import (
    _normalize_structured_content,
    _anthropic_messages_to_chat_request,
    _apply_tool_prompt_to_messages,
    _build_page_extraction_note,
    _build_page_extraction_response_format,
    _build_tool_system_prompt,
    _chat_completion_sse_chunk,
    _detect_user_prefix_contract,
    _display_app_name,
    _derive_app_key,
    _fresh_thread_from_header,
    _infer_expected_item_count,
    _latest_turn_messages,
    _looks_like_instruction_prefix,
    _parse_tool_calls,
    _parse_tool_calls_with_recovery,
    _merge_header_rows_in_array,
    _structured_cardinality_mismatch,
    _should_use_line_cardinality_fallback,
    _tab_session_key,
    _validate_chat_request,
    _responses_input_to_messages,
    _responses_request_to_chat_request,
    _responses_response_from_chat,
    _validate_responses_request,
)
from src.api.browser_gate import browser_access_lock
from src.api import routes as native_routes
from src.api import openai_routes as openai_routes_module
from src.api.attachment_expander import AttachmentPageDescriptor
from src.api.openai_schemas import (
    ChatCompletionRequest,
    ChatMessage,
    ResponsesRequest,
    ResponsesResponse,
    ChatCompletionResponse,
    UsageInfo,
    Choice,
    ChoiceMessage,
    ResponseOutputMessage,
    ResponseOutputText,
    ResponsesUsageInfo,
    ToolCall,
    ToolDefinition,
    FunctionDefinition,
    FunctionCallInfo,
    ReasoningOptions,
)


def _make_request(headers: dict[str, str] | None = None, client_host: str = "127.0.0.1") -> Request:
    hdrs = []
    for key, value in (headers or {}).items():
        hdrs.append((key.lower().encode("latin-1"), value.encode("latin-1")))

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/v1/chat/completions",
        "headers": hdrs,
        "client": (client_host, 12345),
        "server": ("testserver", 80),
        "scheme": "http",
        "query_string": b"",
    }
    return Request(scope)


async def _collect_stream(stream_response) -> list[bytes]:
    chunks: list[bytes] = []
    async for chunk in stream_response.body_iterator:
        if isinstance(chunk, bytes):
            chunks.append(chunk)
        else:
            chunks.append(chunk.encode("utf-8"))
    return chunks


class OpenAIRoutesHelpersTests(unittest.TestCase):
    def test_remote_attachment_rejects_private_literal_ip(self) -> None:
        ok, reason, addresses = openai_routes_module._validate_remote_attachment_url(
            "https://127.0.0.1/private.pdf"
        )
        self.assertFalse(ok)
        self.assertIn("private or non-routable", reason)
        self.assertEqual(addresses, [])

    def test_remote_attachment_rejects_malformed_ipv6_url(self) -> None:
        ok, reason, addresses = openai_routes_module._validate_remote_attachment_url(
            "https://[invalid/file"
        )
        self.assertFalse(ok)
        self.assertIn("malformed", reason)
        self.assertEqual(addresses, [])

    def test_download_remote_attachment_enforces_overall_deadline(self) -> None:
        class FakeResponse:
            status = 200

            def getheader(self, name: str, default=None):
                if name == "Content-Type":
                    return "application/octet-stream"
                return default

            def read(self, _size: int = -1) -> bytes:
                time.sleep(0.05)
                return b"x"

            def close(self) -> None:
                return None

        class FakeConnection:
            def close(self) -> None:
                return None

        import tempfile
        import time

        original_timeout = openai_routes_module.Config.REMOTE_ATTACHMENT_TIMEOUT_SECONDS
        try:
            openai_routes_module.Config.REMOTE_ATTACHMENT_TIMEOUT_SECONDS = 1
            with tempfile.TemporaryDirectory() as tmp:
                filepath_base = f"{tmp}/slow"
                with patch.object(
                    openai_routes_module,
                    "_validate_remote_attachment_url",
                    return_value=(True, "", ["93.184.216.34"]),
                ), patch.object(
                    openai_routes_module,
                    "_open_pinned_remote",
                    return_value=(FakeConnection(), FakeResponse()),
                ), patch.object(openai_routes_module.time, "monotonic", side_effect=[0.0, 0.0, 2.0]):
                    with self.assertRaises(openai_routes_module.RemoteAttachmentError) as ctx:
                        openai_routes_module._download_remote_attachment(
                            "https://example.test/slow.bin",
                            filepath_base,
                        )
                self.assertIn("timed out", str(ctx.exception))
        finally:
            openai_routes_module.Config.REMOTE_ATTACHMENT_TIMEOUT_SECONDS = original_timeout

    def test_download_remote_attachment_rejects_truncated_body(self) -> None:
        class FakeResponse:
            status = 200

            def __init__(self) -> None:
                self._chunks = [b"abc", b""]

            def getheader(self, name: str, default=None):
                if name == "Content-Length":
                    return "100"
                if name == "Content-Type":
                    return "application/octet-stream"
                return default

            def read(self, _size: int = -1) -> bytes:
                return self._chunks.pop(0) if self._chunks else b""

            def close(self) -> None:
                return None

        class FakeConnection:
            def close(self) -> None:
                return None

        import tempfile

        with tempfile.TemporaryDirectory() as tmp:
            filepath_base = f"{tmp}/truncated"
            with patch.object(
                openai_routes_module,
                "_validate_remote_attachment_url",
                return_value=(True, "", ["93.184.216.34"]),
            ), patch.object(
                openai_routes_module,
                "_open_pinned_remote",
                return_value=(FakeConnection(), FakeResponse()),
            ):
                with self.assertRaises(openai_routes_module.RemoteAttachmentError) as ctx:
                    openai_routes_module._download_remote_attachment(
                        "https://example.test/file.bin",
                        filepath_base,
                    )
            self.assertIn("truncated", str(ctx.exception))
            self.assertFalse(os.path.exists(f"{filepath_base}.bin"))

    def test_download_remote_attachment_raises_for_policy_rejection(self) -> None:
        with patch.object(
            openai_routes_module,
            "_validate_remote_attachment_url",
            return_value=(False, "plain-http remote attachments are disabled", []),
        ):
            with self.assertRaises(openai_routes_module.RemoteAttachmentError) as ctx:
                openai_routes_module._download_remote_attachment(
                    "http://example.test/a.png",
                    "/tmp/mimicgate_policy",
                )
        self.assertIn("plain-http", str(ctx.exception))

    def test_download_file_propagates_remote_attachment_error(self) -> None:
        async def _run() -> None:
            with patch.object(
                openai_routes_module,
                "_download_remote_attachment",
                side_effect=openai_routes_module.RemoteAttachmentError(
                    "plain-http remote attachments are disabled"
                ),
            ):
                with self.assertRaises(openai_routes_module.RemoteAttachmentError):
                    await openai_routes_module._download_file("http://example.test/a.png")

        asyncio.run(_run())

    def test_download_file_offloads_remote_work_to_thread(self) -> None:
        async def _run() -> None:
            calls: list[tuple] = []

            async def fake_to_thread(fn, *args):
                calls.append((fn, args))
                return fn(*args)

            with patch.object(
                openai_routes_module.asyncio,
                "to_thread",
                fake_to_thread,
            ), patch.object(
                openai_routes_module,
                "_download_remote_attachment",
                return_value="/tmp/ok.bin",
            ) as download:
                path = await openai_routes_module._download_file(
                    "https://example.test/ok.bin"
                )

            self.assertEqual(path, "/tmp/ok.bin")
            self.assertEqual(len(calls), 1)
            self.assertEqual(calls[0][0], download)
            download.assert_called_once()

        asyncio.run(_run())

    def test_remote_attachment_rejects_plain_http_by_default(self) -> None:
        original = openai_routes_module.Config.REMOTE_ATTACHMENT_ALLOW_HTTP
        try:
            openai_routes_module.Config.REMOTE_ATTACHMENT_ALLOW_HTTP = False
            ok, reason, addresses = openai_routes_module._validate_remote_attachment_url(
                "http://93.184.216.34/file.pdf"
            )
            self.assertFalse(ok)
            self.assertIn("plain-http", reason)
            self.assertEqual(addresses, [])
        finally:
            openai_routes_module.Config.REMOTE_ATTACHMENT_ALLOW_HTTP = original

    def test_remote_attachment_rejects_mixed_public_private_dns(self) -> None:
        answers = [
            (openai_routes_module.socket.AF_INET, openai_routes_module.socket.SOCK_STREAM, 6, "", ("93.184.216.34", 0)),
            (openai_routes_module.socket.AF_INET, openai_routes_module.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 0)),
        ]
        with patch.object(openai_routes_module.socket, "getaddrinfo", return_value=answers):
            self.assertEqual(
                openai_routes_module._remote_attachment_addresses("example.test"),
                [],
            )

    def test_pinned_http_connection_connects_to_validated_ip(self) -> None:
        sentinel_socket = object()
        with patch.object(
            openai_routes_module.socket,
            "create_connection",
            return_value=sentinel_socket,
        ) as create_connection:
            connection = openai_routes_module._PinnedHTTPConnection(
                "example.test",
                "93.184.216.34",
                80,
                5,
            )
            connection.connect()

        create_connection.assert_called_once_with(
            ("93.184.216.34", 80),
            5,
            None,
        )
        self.assertIs(connection.sock, sentinel_socket)

    def test_remote_attachment_extension_prefers_content_type(self) -> None:
        self.assertEqual(
            openai_routes_module._extension_from_remote_response(
                "https://example.test/download.bin",
                "application/pdf; charset=binary",
            ),
            "pdf",
        )
    def test_models_endpoint_lists_base_models_and_accepts_effort_alias(self) -> None:
        with patch.object(openai_routes_module.Config, "PROVIDER", "chatgpt"), patch(
            "src.chatgpt.model_registry.Config.CHATGPT_MODEL_ALIASES",
            "gpt-5.5=GPT-5.5,gpt-5.5-high=GPT-5.5",
        ), patch.object(openai_routes_module, "_client", None):
            response = asyncio.run(openai_routes_module.list_models())
            self.assertEqual([model.id for model in response.data],
                             ["mimicgate-browser", "catgpt-browser", "gpt-5.5"])
            request = ChatCompletionRequest(
                model="gpt-5.5-high", messages=[ChatMessage(role="user", content="hello")],
            )
            _validate_chat_request(request)

    def test_chat_reasoning_field_is_forwarded_and_partitions_cache(self) -> None:
        requests = [
            ChatCompletionRequest(model="gpt-5.5", reasoning_effort=effort,
                                  messages=[ChatMessage(role="user", content="hello")])
            for effort in ("medium", "high")
        ]
        self.assertEqual([openai_routes_module._chat_reasoning_effort(req) for req in requests],
                         ["medium", "high"])
        keys = [openai_routes_module._cache_key_for_request_with_app(req, "") for req in requests]
        self.assertNotEqual(keys[0], keys[1])

    def test_fresh_thread_header_validation(self) -> None:
        for header in ("x-mimicgate-thread-mode", "x-catgpt-thread-mode"):
            with self.subTest(header=header):
                self.assertTrue(_fresh_thread_from_header(_make_request({header: "fresh"})))
                with self.assertRaises(HTTPException):
                    _fresh_thread_from_header(_make_request({header: "reuse"}))
        self.assertFalse(_fresh_thread_from_header(_make_request()))

    def test_mimicgate_header_takes_precedence_over_legacy(self) -> None:
        request = _make_request({
            "x-mimicgate-thread-mode": "reuse",
            "x-catgpt-thread-mode": "fresh",
        })
        with self.assertRaises(HTTPException):
            _fresh_thread_from_header(request)

    def test_fresh_thread_rejects_explicit_routing(self) -> None:
        for field in ("conversation_id", "thread_id"):
            request = ChatCompletionRequest(
                messages=[ChatMessage(role="user", content="hello")],
                **{field: "route-1"},
            )
            with self.subTest(field=field), self.assertRaises(HTTPException):
                _validate_chat_request(request, fresh_thread=True)

    def test_tool_prompt_honors_none_required_and_specific_choices(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="add_numbers"))]
        self.assertEqual(_build_tool_system_prompt(tools, "none"), "")

        required = _build_tool_system_prompt(tools, "required")
        specific = _build_tool_system_prompt(
            tools,
            {"type": "function", "function": {"name": "add_numbers"}},
        )
        self.assertIn("MUST contain at least one", required)
        self.assertIn("JSON name value MUST be 'add_numbers'", specific)
        self.assertIn("only text transformation", specific)
        self.assertIn("```json", specific)
        self.assertIn("Never place literal control characters", specific)

    def test_tool_parser_preserves_shell_metacharacters_and_escaped_newlines(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="bash"))]
        response = r'''```json
{"tool_calls":[{"name":"bash","arguments":{"command":"find . -name '__pycache__' -o -name 'node_modules'\nprintf 'a\\b'"}}]}
```'''

        calls = _parse_tool_calls(response, tools)

        self.assertIsNotNone(calls)
        arguments = json.loads(calls[0].function.arguments)
        self.assertEqual(
            arguments["command"],
            "find . -name '__pycache__' -o -name 'node_modules'\nprintf 'a\\b'",
        )

    def test_structured_content_unwraps_copied_url_autolinks(self) -> None:
        target = "https://en.wikipedia.org/wiki/Example_(TV_series)"
        response = json.dumps({
            "evidence": [
                {"url": f"[{target}]({target})"},
                {"url": f"[https://en.wikipedia.org/wiki/Example_(TV_series]({target})"},
                {"url": "[official](https://example.com/)"},
                {"url": "[https://a.example/](https://b.example/)"},
            ],
            "reason": f"See [{target}]({target}).",
        })

        payload = json.loads(_normalize_structured_content(response, {"type": "json_object"}))

        self.assertEqual(payload["evidence"][0]["url"], target)
        self.assertEqual(payload["evidence"][1]["url"], target)
        self.assertEqual(payload["evidence"][2]["url"], "[official](https://example.com/)")
        self.assertEqual(payload["evidence"][3]["url"], "[https://a.example/](https://b.example/)")
        self.assertEqual(payload["reason"], f"See {target}.")

    def test_tool_parser_handles_nested_arrays_and_json_like_string_content(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="run"))]
        response = (
            'prefix {"tool_calls":[{"name":"run","arguments":'
            '{"items":[1,{"value":"]}"}],"text":"literal ]} content"}}]} suffix'
        )

        calls = _parse_tool_calls(response, tools)

        arguments = json.loads(calls[0].function.arguments)
        self.assertEqual(arguments["items"][1]["value"], "]}")
        self.assertEqual(arguments["text"], "literal ]} content")

    def test_tool_parser_repairs_literal_newline_inside_json_string(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="bash"))]
        response = '{"tool_calls":[{"name":"bash","arguments":{"command":"pwd\necho ok"}}]}'

        calls = _parse_tool_calls(response, tools)

        arguments = json.loads(calls[0].function.arguments)
        self.assertEqual(arguments["command"], "pwd\necho ok")

    def test_tool_parser_rejects_malformed_tool_payload(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="bash"))]
        with self.assertRaisesRegex(ValueError, "Malformed tool-call JSON"):
            _parse_tool_calls('{"tool_calls":[{"name":"bash"}', tools)

    def test_tool_recovery_retries_malformed_payload_once(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="bash"))]

        class FakeClient:
            def __init__(self) -> None:
                self.prompts: list[str] = []

            async def send_message(self, prompt: str, **_kwargs):
                self.prompts.append(prompt)
                return types.SimpleNamespace(
                    message='```json\n{"tool_calls":[{"name":"bash","arguments":{"command":"find __pycache__"}}]}\n```'
                )

        client = FakeClient()
        calls, _, retry_result = asyncio.run(
            _parse_tool_calls_with_recovery(
                client,
                '{"tool_calls":[{"name":"bash"}',
                tools,
                "auto",
                "catgpt-browser",
                {},
            )
        )

        self.assertEqual(len(client.prompts), 1)
        self.assertIn("fenced code block", client.prompts[0])
        self.assertIsNotNone(retry_result)
        arguments = json.loads(calls[0].function.arguments)
        self.assertEqual(arguments["command"], "find __pycache__")

    def test_tool_recovery_does_not_retry_normal_auto_mode_prose(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="bash"))]

        class FakeClient:
            async def send_message(self, *_args, **_kwargs):
                raise AssertionError("normal prose must not trigger a retry")

        calls, text, retry_result = asyncio.run(
            _parse_tool_calls_with_recovery(
                FakeClient(),
                "There is no tool call to make.",
                tools,
                "auto",
                "catgpt-browser",
                {},
            )
        )

        self.assertIsNone(calls)
        self.assertEqual(text, "There is no tool call to make.")
        self.assertIsNone(retry_result)

    def test_tool_recovery_returns_502_when_required_retry_is_still_prose(self) -> None:
        tools = [ToolDefinition(function=FunctionDefinition(name="bash"))]

        class FakeClient:
            async def send_message(self, *_args, **_kwargs):
                return types.SimpleNamespace(message="Still no tool call.")

        with self.assertRaises(HTTPException) as context:
            asyncio.run(
                _parse_tool_calls_with_recovery(
                    FakeClient(),
                    "No tool call.",
                    tools,
                    "required",
                    "catgpt-browser",
                    {},
                )
            )

        self.assertEqual(context.exception.status_code, 502)

    def test_tool_prompt_prefixes_latest_text_user_turn_without_mutation(self) -> None:
        messages = [
            ChatMessage(role="assistant", content="Earlier answer"),
            ChatMessage(role="user", content="Call add_numbers"),
        ]
        updated = _apply_tool_prompt_to_messages(messages, "Return JSON")
        self.assertEqual(updated[0], messages[0])
        self.assertIn("Return JSON", updated[1].content)
        self.assertIn("Latest request to transform:\nCall add_numbers", updated[1].content)
        self.assertEqual(messages[1].content, "Call add_numbers")

    def test_tool_prompt_preserves_multimodal_content(self) -> None:
        original_parts = [
            {"type": "text", "text": "Describe this"},
            {"type": "image_url", "image_url": {"url": "data:image/png;base64,AA=="}},
        ]
        updated = _apply_tool_prompt_to_messages(
            [ChatMessage(role="user", content=original_parts)],
            "Return JSON",
        )
        self.assertEqual(updated[0].content[1:], original_parts)
        self.assertIn("Return JSON", updated[0].content[0]["text"])

    def test_route_families_share_browser_access_lock(self) -> None:
        self.assertIs(native_routes.browser_access_lock, browser_access_lock)
        self.assertIs(openai_routes_module.browser_access_lock, browser_access_lock)

    def test_derive_app_key_prefers_user(self) -> None:
        req = ChatCompletionRequest(
            messages=[ChatMessage(role="user", content="hello")],
            user="KaraKeep",
        )
        http_req = _make_request({"x-app-name": "mealie"})
        app_key = _derive_app_key(req, http_req)
        self.assertEqual(app_key, "user:karakeep")

    def test_derive_app_key_uses_app_header(self) -> None:
        req = ChatCompletionRequest(messages=[ChatMessage(role="user", content="hello")])
        http_req = _make_request({"x-app-name": "KaraKeep"})
        app_key = _derive_app_key(req, http_req)
        self.assertEqual(app_key, "hdr:x-app-name:karakeep")

    def test_derive_app_key_falls_back_to_origin(self) -> None:
        req = ChatCompletionRequest(messages=[ChatMessage(role="user", content="hello")])
        http_req = _make_request({"origin": "https://app.example.com/path"})
        app_key = _derive_app_key(req, http_req)
        self.assertEqual(app_key, "origin:app.example.com")

    def test_derive_app_key_prefers_endpoint_name(self) -> None:
        req = ChatCompletionRequest(
            messages=[ChatMessage(role="user", content="hello")],
            user="karakeep",
        )
        http_req = _make_request({"x-app-name": "mealie"})
        app_key = _derive_app_key(req, http_req, endpoint_app_name="linkwarden")
        self.assertEqual(app_key, "endpoint:linkwarden")

    def test_display_app_name_from_user_key(self) -> None:
        self.assertEqual(_display_app_name("user:karakeep"), "karakeep")

    def test_display_app_name_from_header_key(self) -> None:
        self.assertEqual(_display_app_name("hdr:x-app-name:mealie"), "mealie")

    def test_line_fallback_rejects_instruction_heavy_prompt(self) -> None:
        text = (
            "[System instructions]\n"
            "You must respond with valid JSON only.\n"
            "$schema: http://json-schema.org/draft-07/schema#\n"
            "<TEXT_CONTENT>\n"
            "TABLE OF CONTENTS\n"
        )
        self.assertFalse(_should_use_line_cardinality_fallback(text))

    def test_line_fallback_accepts_compact_item_list(self) -> None:
        text = "one line\nsecond line\nthird line"
        self.assertTrue(_should_use_line_cardinality_fallback(text))

    def test_infer_expected_item_count_from_json_array(self) -> None:
        messages = [
            ChatMessage(
                role="user",
                content='{"ingredients":[{"food":"salt"},{"food":"pepper"},{"food":"oil"}]}',
            )
        ]
        self.assertEqual(_infer_expected_item_count(messages), 3)

    def test_infer_expected_item_count_skips_instruction_prompt(self) -> None:
        prompt = (
            "[System instructions]\n"
            "You must respond with valid JSON only.\n"
            "$schema\n"
            "<TEXT_CONTENT>\n"
            "line A\nline B\nline C\n"
        )
        messages = [ChatMessage(role="user", content=prompt)]
        self.assertIsNone(_infer_expected_item_count(messages))

    def test_merge_header_rows_moves_header_into_next_note(self) -> None:
        items = [
            {"quantity": None, "unit": None, "food": None, "note": "TO SERVE"},
            {"quantity": 8, "unit": None, "food": "chapattis", "note": None},
        ]
        merged = _merge_header_rows_in_array(items)
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["food"], "chapattis")
        self.assertEqual(merged[0]["note"], "TO SERVE")

    def test_instruction_prefix_heuristic_detects_prompt_markers(self) -> None:
        text = (
            "[System instruction: You must respond with valid JSON only]\n"
            "Follow it strictly.\n"
            "<TEXT_CONTENT>\n"
        )
        self.assertTrue(_looks_like_instruction_prefix(text))

    def test_detect_user_prefix_contract_finds_large_shared_prefix(self) -> None:
        prefix = (
            "[System instruction: You must respond with valid JSON only]\n"
            "You are an expert tagger.\n"
            "Follow it strictly.\n"
            "<TEXT_CONTENT>\n"
            + ("A" * 500)
            + "\n"
        )
        prev_text = prefix + "URL: one\nTitle: alpha article"
        curr_text = prefix + "URL: two\nTitle: beta article"
        detected = _detect_user_prefix_contract(prev_text, curr_text)
        self.assertIsNotNone(detected)
        assert detected is not None
        found_prefix, tail = detected
        self.assertTrue(found_prefix.startswith("[System instruction"))
        self.assertTrue(tail.endswith("URL: two\nTitle: beta article"))

    def test_detect_user_prefix_contract_rejects_short_or_non_instruction_prefix(self) -> None:
        prev_text = ("hello world\n" * 20) + "tail one"
        curr_text = ("hello world\n" * 20) + "tail two"
        self.assertIsNone(_detect_user_prefix_contract(prev_text, curr_text))

    def test_detect_user_prefix_contract_with_text_content_marker(self) -> None:
        fixed = (
            "[System instruction: You must respond with valid JSON only]\n"
            "You are an expert tagger.\n"
            "Rules apply.\n"
            "<TEXT_CONTENT>\n"
        )
        prev_text = fixed + ("A" * 1500)
        curr_text = fixed + ("B" * 1500)
        detected = _detect_user_prefix_contract(prev_text, curr_text)
        self.assertIsNotNone(detected)
        assert detected is not None
        _, tail = detected
        self.assertEqual(tail, "B" * 1500)

    def test_validate_chat_request_rejects_unsupported_model(self) -> None:
        req = ChatCompletionRequest(
            model="not-a-real-model",
            messages=[ChatMessage(role="user", content="hello")],
        )
        with self.assertRaises(HTTPException) as ctx:
            _validate_chat_request(req)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Unsupported model", ctx.exception.detail)

    def test_validate_chat_request_rejects_unknown_page_extraction_mode(self) -> None:
        req = ChatCompletionRequest(
            messages=[ChatMessage(role="user", content="hello")],
            page_extraction={"mode": "table"},
        )
        with self.assertRaises(HTTPException) as ctx:
            _validate_chat_request(req)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Unsupported page_extraction.mode", ctx.exception.detail)

    def test_validate_chat_request_rejects_page_extraction_with_response_format(self) -> None:
        req = ChatCompletionRequest(
            messages=[ChatMessage(role="user", content="hello")],
            response_format="json_object",
            page_extraction={"mode": "structured"},
        )
        with self.assertRaises(HTTPException) as ctx:
            _validate_chat_request(req)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("manages response_format automatically", ctx.exception.detail)

    def test_build_page_extraction_note_lists_pages(self) -> None:
        note = _build_page_extraction_note(
            [
                AttachmentPageDescriptor(source_name="contract.pdf", page_number=1, page_index=1, source_kind="pdf"),
                AttachmentPageDescriptor(source_name="contract.pdf", page_number=2, page_index=2, source_kind="pdf"),
            ]
        )
        self.assertIn("[Per-page extraction]", note)
        self.assertIn("exactly 2 item(s)", note)
        self.assertIn("page_index=1", note)
        self.assertIn("page 2", note)

    def test_build_page_extraction_response_format_requires_pages_array(self) -> None:
        response_format = _build_page_extraction_response_format(
            [AttachmentPageDescriptor(source_name="doc.pdf", page_number=1, page_index=1, source_kind="pdf")]
        )
        self.assertEqual(response_format["type"], "json_schema")
        schema = response_format["json_schema"]["schema"]
        self.assertIn("pages", schema["properties"])
        self.assertEqual(schema["required"], ["pages"])

    def test_structured_cardinality_mismatch_uses_explicit_expected_count(self) -> None:
        messages = [ChatMessage(role="user", content="single page")]
        response_text = '{"pages":[{"page_index":1,"source_name":"a.pdf","page_number":1,"text":"a"}]}'
        self.assertIsNone(_structured_cardinality_mismatch(messages, response_text, expected_count=1))
        mismatch = _structured_cardinality_mismatch(messages, '{"pages":[]}', expected_count=1)
        self.assertEqual(mismatch, (1, 0))



class ResponsesAPITests(unittest.TestCase):
    def test_responses_input_to_messages_string_form(self) -> None:
        """String input becomes a single user message."""
        messages = _responses_input_to_messages("Hello")
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0].role, "user")
        self.assertEqual(messages[0].content, "Hello")

    def test_responses_input_to_messages_with_instructions(self) -> None:
        """Instructions prepended as system message."""
        messages = _responses_input_to_messages("Hello", instructions="Be concise")
        self.assertEqual(len(messages), 2)
        self.assertEqual(messages[0].role, "system")
        self.assertEqual(messages[0].content, "Be concise")
        self.assertEqual(messages[1].role, "user")
        self.assertEqual(messages[1].content, "Hello")

    def test_responses_input_to_messages_list_form(self) -> None:
        """List of input items maps by role/content."""
        from src.api.openai_schemas import ResponseInputItem
        items = [
            ResponseInputItem(role="user", content="Hi"),
            ResponseInputItem(role="assistant", content="Hello!"),
            ResponseInputItem(role="user", content="How are you?"),
        ]
        messages = _responses_input_to_messages(items)
        self.assertEqual(len(messages), 3)
        self.assertEqual(messages[0].role, "user")
        self.assertEqual(messages[0].content, "Hi")
        self.assertEqual(messages[1].role, "assistant")
        self.assertEqual(messages[1].content, "Hello!")

    def test_responses_input_to_messages_content_parts(self) -> None:
        """Input content parts map to OpenAI chat content parts."""
        items = [
            {
                "type": "message",
                "role": "user",
                "content": [
                    {"type": "input_text", "text": "Hello"},
                ],
            }
        ]
        messages = _responses_input_to_messages(items)
        self.assertEqual(len(messages), 1)
        self.assertIsInstance(messages[0].content, list)
        assert isinstance(messages[0].content, list)
        self.assertEqual(messages[0].content[0]["type"], "text")
        self.assertEqual(messages[0].content[0]["text"], "Hello")

    def test_responses_request_to_chat_request_basic(self) -> None:
        """ResponsesRequest translates to ChatCompletionRequest."""
        req = ResponsesRequest(
            model="catgpt-browser",
            input="Hello",
            instructions="Be concise",
            temperature=0.5,
            max_output_tokens=100,
        )
        chat_req = _responses_request_to_chat_request(req)
        self.assertEqual(chat_req.model, "catgpt-browser")
        self.assertEqual(len(chat_req.messages), 2)
        self.assertEqual(chat_req.messages[0].role, "system")
        self.assertEqual(chat_req.temperature, 0.5)
        self.assertEqual(chat_req.max_tokens, 100)

    def test_responses_request_to_chat_request_with_tools(self) -> None:
        """Tools are forwarded to ChatCompletionRequest."""
        req = ResponsesRequest(
            model="catgpt-browser",
            input="What's the weather?",
            tools=[
                {"type": "function", "function": {"name": "get_weather", "description": "Get weather", "parameters": {}}}
            ],
            tool_choice="auto",
        )
        chat_req = _responses_request_to_chat_request(req)
        self.assertEqual(len(chat_req.tools), 1)
        self.assertEqual(chat_req.tool_choice, "auto")

    def test_responses_reasoning_effort_translates_to_chat_field(self) -> None:
        req = ResponsesRequest(
            model="gpt-5.6-sol",
            input="Hello",
            reasoning=ReasoningOptions(effort="high"),
        )
        chat_req = _responses_request_to_chat_request(req)
        self.assertEqual(chat_req.reasoning_effort, "high")

    def test_validate_chat_request_accepts_stream(self) -> None:
        """Stream=true is allowed; route handlers emit pseudo-SSE after completion."""
        req = ChatCompletionRequest(
            model="catgpt-browser",
            messages=[ChatMessage(role="user", content="hello")],
            stream=True,
        )
        _validate_chat_request(req)

    def test_chat_completion_sse_chunk_uses_openai_shape(self) -> None:
        response = ChatCompletionResponse(
            model="catgpt-browser",
            choices=[Choice(message=ChoiceMessage(role="assistant", content="ok"))],
            usage=UsageInfo(prompt_tokens=1, completion_tokens=1, total_tokens=2),
        )
        chunk = _chat_completion_sse_chunk(response, {"content": "ok"})
        self.assertIn('"object":"chat.completion.chunk"', chunk.replace(" ", ""))
        self.assertIn('"content":"ok"', chunk.replace(" ", ""))

    def test_responses_request_to_chat_request_preserves_stream_flag(self) -> None:
        """Responses stream flag is forwarded for route-level SSE handling."""
        req = ResponsesRequest(
            model="catgpt-browser",
            input="Hello",
            stream=True,
        )
        chat_req = _responses_request_to_chat_request(req)
        self.assertTrue(chat_req.stream)

    def test_responses_response_from_chat_converts_content(self) -> None:
        """Chat completion response converts to Responses API format."""
        chat_response = ChatCompletionResponse(
            model="catgpt-browser",
            choices=[
                Choice(
                    message=ChoiceMessage(
                        role="assistant",
                        content="Hello! How can I help?",
                    ),
                )
            ],
            usage=UsageInfo(prompt_tokens=10, completion_tokens=5, total_tokens=15),
        )
        resp = _responses_response_from_chat(chat_response, "catgpt-browser")
        self.assertEqual(resp.object, "response")
        self.assertEqual(len(resp.output), 1)
        self.assertEqual(resp.output[0].role, "assistant")
        self.assertEqual(len(resp.output[0].content), 1)
        self.assertEqual(resp.output[0].content[0].text, "Hello! How can I help?")
        self.assertEqual(resp.usage.input_tokens, 10)
        self.assertEqual(resp.usage.output_tokens, 5)
        self.assertEqual(resp.usage.total_tokens, 15)

    def test_responses_response_from_chat_includes_tool_calls(self) -> None:
        """Tool calls are added to Responses output items."""
        chat_response = ChatCompletionResponse(
            model="catgpt-browser",
            choices=[
                Choice(
                    message=ChoiceMessage(
                        role="assistant",
                        content="Calling tool",
                        tool_calls=[
                            ToolCall(
                                id="call_123",
                                function=FunctionCallInfo(
                                    name="get_weather",
                                    arguments='{"city":"Paris"}',
                                ),
                            )
                        ],
                    ),
                )
            ],
            usage=UsageInfo(prompt_tokens=3, completion_tokens=2, total_tokens=5),
        )
        resp = _responses_response_from_chat(chat_response, "catgpt-browser")
        self.assertEqual(len(resp.output), 2)
        self.assertEqual(resp.output[1].type, "tool_call")

    def test_execute_responses_forwards_app_key_override(self) -> None:
        """Responses execution preserves app-scoped routing keys."""
        captured: dict[str, str] = {}

        async def fake_execute_chat_completion(
            request: ChatCompletionRequest,
            app_key_override: str = "",
            http_request=None,
            **_kwargs,
        ) -> ChatCompletionResponse:
            captured["app_key_override"] = app_key_override
            return ChatCompletionResponse(
                model=request.model,
                choices=[Choice(message=ChoiceMessage(role="assistant", content="ok"))],
                usage=UsageInfo(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            )

        original = openai_routes_module._execute_chat_completion
        openai_routes_module._execute_chat_completion = fake_execute_chat_completion
        try:
            req = ResponsesRequest(model="catgpt-browser", input="Hello")
            resp = asyncio.run(
                openai_routes_module._execute_responses(
                    req,
                    app_key_override="endpoint:n8n",
                )
            )
        finally:
            openai_routes_module._execute_chat_completion = original

        self.assertEqual(captured["app_key_override"], "endpoint:n8n")
        self.assertEqual(resp.output[0].content[0].text, "ok")

    def test_execute_chat_streaming_uses_non_stream_browser_call(self) -> None:
        """Chat stream requests execute the browser call without stream=true."""
        captured: dict[str, bool] = {}

        async def fake_execute_chat_completion(
            request: ChatCompletionRequest,
            app_key_override: str = "",
            http_request=None,
            **_kwargs,
        ) -> ChatCompletionResponse:
            captured["stream"] = bool(request.stream)
            return ChatCompletionResponse(
                model=request.model,
                choices=[Choice(message=ChoiceMessage(role="assistant", content="ok"))],
                usage=UsageInfo(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            )

        original = openai_routes_module._execute_chat_completion
        openai_routes_module._execute_chat_completion = fake_execute_chat_completion
        try:
            req = ChatCompletionRequest(
                model="catgpt-browser",
                messages=[ChatMessage(role="user", content="Hello")],
                stream=True,
            )
            _validate_chat_request(req)

            async def _run_stream_test() -> bytes:
                stream_response = await openai_routes_module._stream_chat_completion(req)
                chunks = await _collect_stream(stream_response)
                return b"".join(chunks)

            body = asyncio.run(_run_stream_test())
        finally:
            openai_routes_module._execute_chat_completion = original

        self.assertFalse(captured["stream"])
        self.assertIn(b"chat.completion.chunk", body)
        self.assertIn(b"[DONE]", body)

    def test_execute_responses_accepts_streaming_clients_without_streaming_browser(self) -> None:
        """Responses stream requests are executed as non-stream browser calls."""
        captured: dict[str, bool] = {}

        async def fake_execute_chat_completion(
            request: ChatCompletionRequest,
            app_key_override: str = "",
            http_request=None,
            **_kwargs,
        ) -> ChatCompletionResponse:
            captured["stream"] = bool(request.stream)
            return ChatCompletionResponse(
                model=request.model,
                choices=[Choice(message=ChoiceMessage(role="assistant", content="ok"))],
                usage=UsageInfo(prompt_tokens=1, completion_tokens=1, total_tokens=2),
            )

        original = openai_routes_module._execute_chat_completion
        openai_routes_module._execute_chat_completion = fake_execute_chat_completion
        try:
            req = ResponsesRequest(model="catgpt-browser", input="Hello", stream=True)
            _validate_responses_request(req)
            resp = asyncio.run(openai_routes_module._execute_responses(req))
        finally:
            openai_routes_module._execute_chat_completion = original

        self.assertFalse(captured["stream"])
        self.assertEqual(resp.output[0].content[0].text, "ok")

    def test_validate_responses_request_rejects_empty_input(self) -> None:
        """Empty input raises HTTPException."""
        req = ResponsesRequest(model="catgpt-browser", input="")
        with self.assertRaises(HTTPException) as ctx:
            _validate_responses_request(req)
        self.assertEqual(ctx.exception.status_code, 400)

    def test_validate_responses_request_rejects_unsupported_model(self) -> None:
        """Unsupported model raises HTTPException."""
        req = ResponsesRequest(model="not-a-model", input="Hello")
        with self.assertRaises(HTTPException) as ctx:
            _validate_responses_request(req)
        self.assertEqual(ctx.exception.status_code, 400)
        self.assertIn("Unsupported model", ctx.exception.detail)

    def test_latest_turn_messages_keeps_system_and_latest_user_tools(self) -> None:
        messages = [
            ChatMessage(role="system", content="Be brief"),
            ChatMessage(role="user", content="first"),
            ChatMessage(role="assistant", content="ok"),
            ChatMessage(role="user", content="second"),
            ChatMessage(role="tool", content="tool-result", tool_call_id="call_1"),
        ]
        pruned = _latest_turn_messages(messages)
        self.assertEqual([m.role for m in pruned], ["system", "user", "tool"])
        self.assertEqual(pruned[1].content, "second")

    def test_tab_session_key_prefers_session_header(self) -> None:
        req = ChatCompletionRequest(
            messages=[ChatMessage(role="user", content="hello")],
            user="alice",
            thread_id="thread-1",
        )
        http_req = _make_request({"x-session-id": "sess-9"})
        self.assertEqual(_tab_session_key(req, http_req, app_key="user:alice"), "sess-9")

    def test_tab_session_key_falls_back_to_app_key(self) -> None:
        req = ChatCompletionRequest(messages=[ChatMessage(role="user", content="hello")])
        self.assertEqual(_tab_session_key(req, None, app_key="endpoint:mealie"), "app:endpoint:mealie")

    def test_anthropic_messages_to_chat_request(self) -> None:
        body = {
            "model": "catgpt-browser",
            "system": "You are helpful",
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": "Hello from Claude Code"}],
                }
            ],
            "session_id": "cli-1",
        }
        converted = _anthropic_messages_to_chat_request(body)
        self.assertEqual(converted.user, "cli-1")
        self.assertEqual(converted.messages[0].role, "system")
        self.assertEqual(converted.messages[1].content, "Hello from Claude Code")


if __name__ == "__main__":
    unittest.main()
