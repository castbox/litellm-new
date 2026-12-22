"""
Test for issue #17209: Clearer error when LLM endpoint returns empty response
"""

from typing import Final
from unittest.mock import AsyncMock, MagicMock

import pytest
from openai._legacy_response import LegacyAPIResponse

from litellm.llms.openai.common_utils import OpenAIError
from litellm.llms.openai.openai import OpenAIChatCompletion


class TestEmptyResponseHandling:
    """Test that empty/invalid responses from LLM endpoints produce clear error messages"""

    def test_sync_empty_string_response_raises_clear_error(self):
        """
        Test that when an OpenAI-compatible endpoint returns an empty string,
        we get a clear error instead of "'str' object has no attribute 'model_dump'"
        """
        openai_chat = OpenAIChatCompletion()

        # Mock the raw response to return an empty string from parse()
        mock_raw_response = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = ""  # Empty string response

        mock_client = MagicMock()
        mock_client.post.return_value = (
            mock_raw_response
        )

        with pytest.raises(OpenAIError) as exc_info:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )

        assert "Empty or invalid response from LLM endpoint" in str(exc_info.value)
        assert "Check the reverse proxy or model server configuration" in str(
            exc_info.value
        )

    def test_sync_none_response_raises_clear_error(self):
        """Test that None response also produces a clear error"""
        openai_chat = OpenAIChatCompletion()

        mock_raw_response = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = None

        mock_client = MagicMock()
        mock_client.post.return_value = (
            mock_raw_response
        )

        with pytest.raises(OpenAIError) as exc_info:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )

        assert "Empty or invalid response from LLM endpoint" in str(exc_info.value)

    def test_valid_response_passes_through(self):
        """Test that a valid response with model_dump passes through correctly"""
        openai_chat = OpenAIChatCompletion()

        # Create a mock response that has model_dump (like a real Pydantic model)
        mock_response = MagicMock()
        mock_response.model_dump.return_value = {"choices": []}

        mock_raw_response = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {"x-request-id": "123"}
        mock_raw_response.parse.return_value = mock_response

        mock_client = MagicMock()
        mock_client.post.return_value = (
            mock_raw_response
        )

        headers, response = openai_chat.make_sync_openai_chat_completion_request(
            openai_client=mock_client,
            data={"messages": [{"role": "user", "content": "test"}]},
            timeout=30,
            logging_obj=MagicMock(),
        )

        assert response == mock_response
        assert headers == {"x-request-id": "123"}

    def test_sync_streaming_response_passes_through_without_model_dump(self):
        """
        Test that streaming responses (which don't have model_dump) pass through
        correctly without raising an error. This validates the fix for VLLM streaming.
        """
        openai_chat = OpenAIChatCompletion()

        # Create a mock response WITHOUT model_dump (like an AsyncStream/Iterator)
        mock_stream = MagicMock(spec=[])  # spec=[] means no attributes

        mock_raw_response = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {"x-request-id": "123"}
        mock_raw_response.parse.return_value = mock_stream

        mock_client = MagicMock()
        mock_client.post.return_value = (
            mock_raw_response
        )

        # Key: data has stream=True - this should bypass the model_dump check
        headers, response = openai_chat.make_sync_openai_chat_completion_request(
            openai_client=mock_client,
            data={"messages": [{"role": "user", "content": "test"}], "stream": True},
            timeout=30,
            logging_obj=MagicMock(),
        )

        assert response == mock_stream
        assert headers == {"x-request-id": "123"}

    def test_sync_oversized_sse_string_response_is_truncated(self) -> None:
        openai_chat: Final = OpenAIChatCompletion()
        sse_chunk: Final = 'data: {"id":"chatcmpl-1","choices":[{"delta":{"content":"hello"}}]}\n\n'
        oversized_sse: Final = sse_chunk * (1024 * 1024 // len(sse_chunk))

        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = oversized_sse

        mock_client: Final = MagicMock()
        mock_client.post.return_value = mock_raw_response

        with pytest.raises(OpenAIError) as exc_info:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )

        error_message: Final = str(exc_info.value)
        assert exc_info.value.status_code == 500
        assert "Empty or invalid response from LLM endpoint" in error_message
        assert "Check the reverse proxy or model server configuration" in error_message
        assert f"[truncated, total {len(oversized_sse)} chars]" in error_message
        assert len(error_message) < 4096

    @pytest.mark.asyncio
    async def test_async_oversized_sse_string_response_is_truncated(self) -> None:
        openai_chat: Final = OpenAIChatCompletion()
        sse_chunk: Final = 'data: {"id":"chatcmpl-1","choices":[{"delta":{"content":"hello"}}]}\n\n'
        oversized_sse: Final = sse_chunk * (8 * 1024 * 1024 // len(sse_chunk))

        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = oversized_sse

        mock_aclient: Final = MagicMock()
        mock_aclient.post = AsyncMock(return_value=mock_raw_response)

        with pytest.raises(OpenAIError) as exc_info:
            await openai_chat.make_openai_chat_completion_request(
                openai_aclient=mock_aclient,
                data={"messages": [{"role": "user", "content": "test"}], "stream": False},
                timeout=30,
                logging_obj=MagicMock(),
            )

        error_message: Final = str(exc_info.value)
        assert exc_info.value.status_code == 500
        assert "Empty or invalid response from LLM endpoint" in error_message
        assert "Check the reverse proxy or model server configuration" in error_message
        assert f"[truncated, total {len(oversized_sse)} chars]" in error_message
        assert len(error_message) < 4096

    def test_sync_oversized_non_string_invalid_response_is_truncated(self) -> None:
        import tracemalloc

        openai_chat: Final = OpenAIChatCompletion()
        oversized_payload: Final = {"raw": "x" * (8 * 1024 * 1024)}

        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = oversized_payload

        mock_client: Final = MagicMock()
        mock_client.post.return_value = mock_raw_response

        tracemalloc.start()
        try:
            with pytest.raises(OpenAIError) as exc_info:
                openai_chat.make_sync_openai_chat_completion_request(
                    openai_client=mock_client,
                    data={"messages": [{"role": "user", "content": "test"}]},
                    timeout=30,
                    logging_obj=MagicMock(),
                )
            _, peak_bytes = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        error_message: Final = str(exc_info.value)
        assert exc_info.value.status_code == 500
        assert "Empty or invalid response from LLM endpoint" in error_message
        assert "[truncated dict]" in error_message
        assert len(error_message) < 4096
        assert peak_bytes < 512 * 1024

    def test_sync_oversized_response_redacts_sk_and_pem_straddling_cut(self) -> None:
        openai_chat: Final = OpenAIChatCompletion()
        sk_secret: Final = "sk-boundarysecret1234567890abcdef"
        straddling_sk_payload: Final = ("a " * 1000) + sk_secret + (" b" * 2000)

        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = straddling_sk_payload

        mock_client: Final = MagicMock()
        mock_client.post.return_value = mock_raw_response

        with pytest.raises(OpenAIError) as exc_info:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )

        sk_message: Final = str(exc_info.value)
        assert "sk-bound" not in sk_message
        assert "REDACTED" in sk_message

        pem_body: Final = ("MIIEowIBAAKCAQEAsecretpemchunk\n" * 800)
        straddling_pem_payload: Final = (
            ("x " * 950)
            + "-----BEGIN RSA PRIVATE KEY-----\n"
            + pem_body
            + "-----END RSA PRIVATE KEY-----"
        )
        mock_raw_response.parse.return_value = straddling_pem_payload

        with pytest.raises(OpenAIError) as pem_exc_info:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )

        pem_message: Final = str(pem_exc_info.value)
        assert "BEGIN RSA PRIVATE KEY" not in pem_message
        assert "secretpemchunk" not in pem_message
        assert "redacted" in pem_message.lower()

    @pytest.mark.parametrize(
        "payload,expected_marker",
        (
            (["item " * 2000] * 500, "[truncated list]"),
            (b"data: " + b"x" * (2 * 1024 * 1024), "<bytes, total 2097158 bytes, redacted> [truncated]"),
        ),
        ids=("oversized_list", "oversized_bytes"),
    )
    def test_sync_oversized_list_and_bytes_responses_are_bounded(
        self,
        payload: object,
        expected_marker: str,
    ) -> None:
        openai_chat: Final = OpenAIChatCompletion()
        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = payload

        mock_client: Final = MagicMock()
        mock_client.post.return_value = mock_raw_response

        with pytest.raises(OpenAIError) as exc_info:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )

        error_message: Final = str(exc_info.value)
        assert exc_info.value.status_code == 500
        assert expected_marker in error_message
        assert len(error_message) < 4096

    @pytest.mark.asyncio
    @pytest.mark.parametrize("factory", (bytes, bytearray), ids=("bytes", "bytearray"))
    async def test_bytes_and_bytearray_responses_never_leak_pem_sync_and_async(
        self,
        factory: type[bytes] | type[bytearray],
    ) -> None:
        import logging

        from litellm._logging import JsonFormatter, SecretRedactionFilter

        openai_chat: Final = OpenAIChatCompletion()
        pem_bytes: Final = factory(
            b"prefix " * 250
            + b"-----BEGIN RSA PRIVATE KEY-----\n"
            + b"MIIEowIBAAKCAQEAsecretbytespemchunk\n" * 400
            + b"-----END RSA PRIVATE KEY-----"
        )

        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.return_value = pem_bytes

        mock_client: Final = MagicMock()
        mock_client.post.return_value = mock_raw_response
        with pytest.raises(OpenAIError) as sync_exc:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )

        mock_aclient: Final = MagicMock()
        mock_aclient.post = AsyncMock(return_value=mock_raw_response)
        with pytest.raises(OpenAIError) as async_exc:
            await openai_chat.make_openai_chat_completion_request(
                openai_aclient=mock_aclient,
                data={"messages": [{"role": "user", "content": "test"}], "stream": False},
                timeout=30,
                logging_obj=MagicMock(),
            )

        for exc in (sync_exc.value, async_exc.value):
            msg: Final = str(exc)
            assert "secretbytespemchunk" not in msg
            assert "PRIVATE KEY" not in msg
            assert str(len(pem_bytes)) in msg
            record: Final = logging.LogRecord("LiteLLM Proxy", logging.ERROR, "x.py", 1, msg, (), None)
            assert SecretRedactionFilter().filter(record) is True
            rendered: Final = JsonFormatter().format(record)
            assert "secretbytespemchunk" not in rendered
            assert "PRIVATE KEY" not in rendered

    def test_bounded_formatting_for_huge_dict_nested_bytes_subclasses_control_chars_and_ellipsis(self) -> None:
        import tracemalloc

        openai_chat: Final = OpenAIChatCompletion()

        def trigger(payload: object) -> tuple[str, int]:
            mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
            mock_raw_response.headers = {}
            mock_raw_response.parse.return_value = payload
            mock_client: Final = MagicMock()
            mock_client.post.return_value = mock_raw_response
            tracemalloc.start()
            try:
                with pytest.raises(OpenAIError) as exc_info:
                    openai_chat.make_sync_openai_chat_completion_request(
                        openai_client=mock_client,
                        data={"messages": [{"role": "user", "content": "test"}]},
                        timeout=30,
                        logging_obj=MagicMock(),
                    )
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()
            return str(exc_info.value), peak

        many_keys_dict: Final = {f"k{i}": i for i in range(300_000)}
        dict_msg, dict_peak = trigger(many_keys_dict)
        assert dict_peak < 512 * 1024
        assert "300000" in dict_msg
        assert len(dict_msg) < 2500

        nested_bytes_dict: Final = {"blob": b"B" * (8 * 1024 * 1024)}
        nested_msg, nested_peak = trigger(nested_bytes_dict)
        assert nested_peak < 512 * 1024
        assert len(nested_msg) < 2500

        class _BoomObject:
            def __repr__(self) -> str:
                raise AssertionError("__repr__ must not be called")

            def __str__(self) -> str:
                raise AssertionError("__str__ must not be called")

            def __len__(self) -> int:
                raise AssertionError("__len__ must not be called")

        boom_msg, _ = trigger(_BoomObject())
        assert "<object>" in boom_msg

        class _EvilDict(dict):
            def __repr__(self) -> str:
                raise AssertionError("subclass __repr__ must not be called")

            def __len__(self) -> int:
                raise AssertionError("subclass __len__ must not be called")

        evil_msg, _ = trigger(_EvilDict(a=1))
        assert "<object>" in evil_msg

        control_msg, _ = trigger("\x00" * 2500)
        assert len(control_msg) < 2300

        ellipsis_msg, _ = trigger("wait ... ok")
        assert "wait ... ok" in ellipsis_msg
        assert "[truncated" not in ellipsis_msg

    def test_sync_parse_exception_wrapping_bounds_oversized_exception_and_memory(self) -> None:
        import tracemalloc

        openai_chat: Final = OpenAIChatCompletion()
        huge_error: Final = ValueError("parse boom " + ("x" * (8 * 1024 * 1024)))

        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.side_effect = huge_error

        mock_client: Final = MagicMock()
        mock_client.post.return_value = mock_raw_response

        tracemalloc.start()
        try:
            with pytest.raises(Exception) as exc_info:
                openai_chat.make_sync_openai_chat_completion_request(
                    openai_client=mock_client,
                    data={"messages": [{"role": "user", "content": "test"}]},
                    timeout=30,
                    logging_obj=MagicMock(),
                )
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        msg: Final = str(exc_info.value)
        assert len(msg) < 2500
        assert peak < 512 * 1024
        assert "ValueError" in msg

    def test_format_safe_error_preview_max_chars_and_metaclass_safety(self) -> None:
        from litellm.litellm_core_utils.secret_redaction import format_safe_error_preview

        class _ExplodingMeta(type):
            def __eq__(cls, other: object) -> bool:
                raise AssertionError("metaclass __eq__ must not be called")

        class _MetaObj(metaclass=_ExplodingMeta):
            pass

        long_name_cls: Final = type("X" * 20_000, (), {})
        samples: Final = (
            None,
            True,
            12345,
            1 << 2048,
            3.14,
            "hello world",
            "x" * 20_000,
            b"secret-bytes" * 10,
            bytearray(b"secret-bytes" * 10),
            {"a": 1},
            [1, 2, 3],
            (1, 2),
            {1, 2},
            frozenset({1, 2}),
            _MetaObj(),
            long_name_cls(),
        )
        for max_chars in (-5, 0, 1, 12):
            expected_cap: Final = max(0, max_chars)
            for sample in samples:
                rendered = format_safe_error_preview(sample, max_chars=max_chars)
                assert len(rendered) <= expected_cap
        assert len(format_safe_error_preview(long_name_cls())) <= 2048
