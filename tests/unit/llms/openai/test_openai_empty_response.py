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
        straddling_sk_payload: Final = ("a " * 1020) + sk_secret + (" b" * 2000)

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
        assert "REDACTED" in pem_message

    @pytest.mark.parametrize(
        "payload,expected_marker",
        (
            (["item " * 2000] * 500, "[truncated list]"),
            (b"data: " + b"x" * (2 * 1024 * 1024), "[truncated bytes, total"),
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
