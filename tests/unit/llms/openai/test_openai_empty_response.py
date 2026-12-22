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

    @pytest.mark.asyncio
    async def test_async_parse_exception_and_acompletion_bound_oversized_secret_errors(self) -> None:
        import tracemalloc

        from litellm.llms.openai.chat.gpt_transformation import OpenAIGPTConfig
        from litellm.types.utils import ModelResponse

        openai_chat: Final = OpenAIChatCompletion()
        secret_marker: Final = "MOCKCHAIN_SECRET_TOKEN_987654321"
        payloads: Final = (
            ValueError(f"password={secret_marker} " + ("test " * 1_700_000)),
            ValueError(
                f"Authorization: Bearer {secret_marker} "
                + ('data: {"id":"c1","choices":[{"delta":{"content":"hi"}}]}\n\n' * 130_000)
            ),
            ValueError("sk-synthetic32mbkey1234567890 " + ("z" * (32 * 1024 * 1024))),
            ValueError("multi-arg-one", f"password={secret_marker}"),
            ValueError({"blob": b"B" * (8 * 1024 * 1024)}),
        )

        for err in payloads:
            mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
            mock_raw_response.headers = {}
            mock_raw_response.parse.side_effect = err

            mock_aclient: Final = MagicMock()
            mock_aclient.post = AsyncMock(return_value=mock_raw_response)

            tracemalloc.start()
            try:
                with pytest.raises(OpenAIError) as exc_info:
                    await openai_chat.make_openai_chat_completion_request(
                        openai_aclient=mock_aclient,
                        data={"messages": [{"role": "user", "content": "test"}], "stream": False},
                        timeout=30,
                        logging_obj=MagicMock(),
                    )
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()

            msg = str(exc_info.value)
            assert len(msg) < 2500
            assert secret_marker not in msg
            assert "sk-synthetic32mbkey" not in msg
            assert peak < 512 * 1024

        mock_raw_acompletion: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_acompletion.headers = {}
        mock_raw_acompletion.parse.side_effect = ValueError(f"password={secret_marker} " + ("test " * 1_700_000))
        mock_aclient_full: Final = MagicMock()
        mock_aclient_full.post = AsyncMock(return_value=mock_raw_acompletion)
        mock_logging_obj: Final = MagicMock()

        tracemalloc.start()
        try:
            with pytest.raises(OpenAIError) as acompletion_exc:
                await openai_chat.acompletion(
                    messages=[{"role": "user", "content": "test"}],
                    optional_params={},
                    litellm_params={},
                    provider_config=OpenAIGPTConfig(),
                    model="gpt-4o",
                    model_response=ModelResponse(),
                    logging_obj=mock_logging_obj,
                    timeout=30,
                    api_key="sk-test-key-1234567890",
                    client=mock_aclient_full,
                )
            _, acompletion_peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()

        acompletion_msg: Final = str(acompletion_exc.value)
        assert len(acompletion_msg) < 2500
        assert secret_marker not in acompletion_msg
        assert acompletion_peak < 1024 * 1024

    @pytest.mark.asyncio
    async def test_sync_and_async_parse_exception_traceback_and_logging_do_not_expand_original(self) -> None:
        import logging
        import traceback
        import tracemalloc

        from litellm._logging import JsonFormatter, SecretRedactionFilter

        openai_chat: Final = OpenAIChatCompletion()
        secret_marker: Final = "MOCKCHAIN_TRACEBACK_SECRET_123456"
        huge_err: Final = ValueError(f"password={secret_marker} " + ("test " * 1_700_000))

        mock_raw_response: Final = MagicMock(spec=LegacyAPIResponse)
        mock_raw_response.headers = {}
        mock_raw_response.parse.side_effect = huge_err

        mock_client: Final = MagicMock()
        mock_client.post.return_value = mock_raw_response
        mock_aclient: Final = MagicMock()
        mock_aclient.post = AsyncMock(return_value=mock_raw_response)

        def verify_exc_formatting(exc: BaseException) -> None:
            exc_info_tuple: Final = (type(exc), exc, exc.__traceback__)
            tracemalloc.start()
            try:
                tb_str = "".join(traceback.format_exception(*exc_info_tuple))
                fmt_exc = logging.Formatter().formatException(exc_info_tuple)
                rec = logging.LogRecord("LiteLLM Proxy", logging.ERROR, "x.py", 1, str(exc), (), exc_info_tuple)
                assert SecretRedactionFilter().filter(rec) is True
                json_out = JsonFormatter().format(rec)
                _, peak = tracemalloc.get_traced_memory()
            finally:
                tracemalloc.stop()

            assert len(tb_str) < 8192
            assert len(fmt_exc) < 8192
            assert secret_marker not in tb_str
            assert secret_marker not in fmt_exc
            assert secret_marker not in json_out
            assert peak < 1024 * 1024

        try:
            openai_chat.make_sync_openai_chat_completion_request(
                openai_client=mock_client,
                data={"messages": [{"role": "user", "content": "test"}]},
                timeout=30,
                logging_obj=MagicMock(),
            )
            pytest.fail("expected exception")
        except Exception as sync_caught:
            sync_tb = traceback.format_exc()
            assert len(sync_tb) < 8192
            assert secret_marker not in sync_tb
            verify_exc_formatting(sync_caught)

        try:
            await openai_chat.make_openai_chat_completion_request(
                openai_aclient=mock_aclient,
                data={"messages": [{"role": "user", "content": "test"}], "stream": False},
                timeout=30,
                logging_obj=MagicMock(),
            )
            pytest.fail("expected exception")
        except Exception as async_caught:
            async_tb = traceback.format_exc()
            assert len(async_tb) < 8192
            assert secret_marker not in async_tb
            verify_exc_formatting(async_caught)

    def test_format_safe_exception_summary_never_invokes_custom_properties_or_metaclasses(self) -> None:
        from litellm.litellm_core_utils.secret_redaction import format_safe_exception_summary

        class _BrokenArgsExc(Exception):
            @property
            def args(self) -> tuple[object, ...]:
                raise RuntimeError("args property must not be invoked")

            def __str__(self) -> str:
                raise AssertionError("__str__ must not be invoked")

            def __repr__(self) -> str:
                raise AssertionError("__repr__ must not be invoked")

            def __format__(self, spec: str) -> str:
                raise AssertionError("__format__ must not be invoked")

        class _ExplodingAttrExc(Exception):
            def __getattribute__(self, name: str) -> object:
                raise AssertionError(f"__getattribute__({name}) must not be invoked")

        class _ExplodingExcMeta(type):
            def __eq__(cls, other: object) -> bool:
                raise AssertionError("metaclass __eq__ must not be invoked")

            def __getattribute__(cls, name: str) -> object:
                if name in ("__name__", "__module__"):
                    raise AssertionError(f"metaclass __getattribute__({name}) must not be invoked")
                return super().__getattribute__(name)

        class _MetaExc(Exception, metaclass=_ExplodingExcMeta):
            pass

        spoofed_long_cls: Final = type("Z" * 20_000, (Exception,), {"__module__": "builtins"})

        class _UnknownArg:
            def __repr__(self) -> str:
                raise AssertionError("arg __repr__ must not be invoked")

        samples: Final = (
            _BrokenArgsExc("secret_value"),
            _ExplodingAttrExc("boom"),
            _MetaExc("boom"),
            spoofed_long_cls("boom"),
            ValueError(_UnknownArg()),
            ValueError("short error"),
        )
        for max_chars in (0, 1, 12, 2048):
            for exc in samples:
                summary = format_safe_exception_summary(exc, max_chars=max_chars)
                assert len(summary) <= max_chars

        assert format_safe_exception_summary(ValueError("short error")) == "ValueError('short error')"
        assert format_safe_exception_summary(spoofed_long_cls("boom")) == "Exception('boom')"

    @pytest.mark.asyncio
    async def test_acompletion_preserves_sdk_http_error_status_headers_and_body(self) -> None:
        import httpx
        import openai

        from litellm.llms.openai.chat.gpt_transformation import OpenAIGPTConfig
        from litellm.types.utils import ModelResponse

        openai_chat: Final = OpenAIChatCompletion()
        req: Final = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
        resp: Final = httpx.Response(
            429,
            headers={"x-ratelimit-remaining": "0"},
            json={"error": {"message": "rate limited"}},
            request=req,
        )
        sdk_err: Final = openai.RateLimitError(
            "rate limited",
            response=resp,
            body={"error": {"message": "rate limited"}},
        )
        mock_aclient: Final = MagicMock()
        mock_aclient.post = AsyncMock(side_effect=sdk_err)

        with pytest.raises(OpenAIError) as exc_info:
            await openai_chat.acompletion(
                messages=[{"role": "user", "content": "test"}],
                optional_params={},
                litellm_params={},
                provider_config=OpenAIGPTConfig(),
                model="gpt-4o",
                model_response=ModelResponse(),
                logging_obj=MagicMock(),
                timeout=30,
                api_key="sk-test-key-1234567890",
                client=mock_aclient,
            )

        assert exc_info.value.status_code == 429
        assert exc_info.value.headers is not None
        assert exc_info.value.headers.get("x-ratelimit-remaining") == "0"
        assert exc_info.value.body == {"error": {"message": "rate limited"}}
