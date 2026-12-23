"""Tests for LLM client module"""

import json
import logging
from unittest.mock import Mock, patch

import pytest
import requests
from requests.structures import CaseInsensitiveDict

from core.llm import CloudLLMClient, LLMError, LocalLLMClient


def test_ollama_uses_deployment_configuration(monkeypatch):
    monkeypatch.setenv("OLLAMA_BASE_URL", "http://ollama:11434/")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:3b")
    client = LocalLLMClient()
    assert client.base_url == "http://ollama:11434"
    assert client.model == "llama3.2:3b"
    explicit = LocalLLMClient(base_url="http://custom:11434", model="custom")
    assert explicit.base_url == "http://custom:11434"
    assert explicit.model == "custom"


class TestCloudLLMClient:
    """Test suite for the OpenAI-compatible cloud client"""

    def test_requires_api_key(self):
        """Empty/whitespace keys fail loudly instead of 401ing later"""
        with pytest.raises(ValueError):
            CloudLLMClient(api_key="")
        with pytest.raises(ValueError):
            CloudLLMClient(api_key="   ")

    def test_defaults_to_groq(self):
        client = CloudLLMClient(api_key="test-key")
        assert client.base_url == "https://api.groq.com/openai/v1"
        assert client.model == "openai/gpt-oss-120b"
        assert client._headers == {"Authorization": "Bearer test-key"}

    def test_trailing_slash_stripped(self):
        """Avoids '//models' when a base_url is pasted with a trailing slash"""
        client = CloudLLMClient(api_key="k", base_url="https://x.test/v1/")
        assert client.base_url == "https://x.test/v1"

    @patch("core.llm.requests.post")
    def test_generate_text_parses_openai_shape(self, mock_post):
        """Cloud response shape differs from Ollama's - unwrap choices[0]"""
        mock_post.return_value = Mock(
            status_code=200,
            json=Mock(
                return_value={"choices": [{"message": {"content": '  {"a": 1}  '}}]}
            ),
        )
        client = CloudLLMClient(api_key="k")
        assert client.generate_text("prompt") == '{"a": 1}'

    @patch("core.llm.requests.post")
    def test_bad_key_surfaces_actionable_error(self, mock_post):
        mock_post.return_value = Mock(status_code=401, text="unauthorized")
        client = CloudLLMClient(api_key="wrong")
        with pytest.raises(Exception, match="API key rejected"):
            client.generate_text("prompt")

    @patch("core.llm.requests.post")
    def test_rate_limit_surfaces_actionable_error(self, mock_post):
        mock_post.return_value = Mock(status_code=429, text="slow down", headers={})
        client = CloudLLMClient(api_key="k")
        with pytest.raises(Exception, match="rate limit"):
            client.generate_text("prompt")

    @patch("core.llm.requests.get")
    def test_list_models_unwraps_data(self, mock_get):
        mock_get.return_value = Mock(
            status_code=200,
            json=Mock(return_value={"data": [{"id": "m1"}, {"id": "m2"}]}),
        )
        assert CloudLLMClient(api_key="k").list_models() == ["m1", "m2"]

    @patch("core.llm.requests.get")
    def test_check_connection_rejects_bad_key(self, mock_get):
        """A 401 is 'not connected', not an empty model list"""
        mock_get.return_value = Mock(status_code=401, text="unauthorized")
        client = CloudLLMClient(api_key="wrong")
        assert client.check_connection() is False
        assert client.list_models() == []

    @patch("core.llm.requests.get", side_effect=OSError("no network"))
    def test_check_connection_survives_transport_failure(self, mock_get):
        """Offline must return False, not raise into the Streamlit sidebar"""
        assert CloudLLMClient(api_key="k").check_connection() is False

    @patch("core.llm.requests.post")
    def test_inherits_json_pipeline(self, mock_post):
        """generate_json/schema logic is reused, not reimplemented"""
        mock_post.return_value = Mock(
            status_code=200,
            json=Mock(
                return_value={
                    "choices": [{"message": {"content": '```json\n{"ok": true}\n```'}}]
                }
            ),
        )
        assert CloudLLMClient(api_key="k").generate_json("p") == {"ok": True}


@pytest.mark.parametrize(
    "client", [LocalLLMClient(), CloudLLMClient(api_key="k")], ids=["local", "cloud"]
)
@pytest.mark.parametrize(
    "outcome, message",
    [
        ({"return_value": Mock(status_code=404, text="", headers={})}, "Model '"),
        ({"side_effect": requests.exceptions.Timeout()}, "timed out"),
        ({"side_effect": requests.exceptions.ConnectionError("refused")}, "refused"),
    ],
    ids=["missing-model", "timeout", "unreachable"],
)
@patch("core.llm.requests.get", side_effect=OSError("no network"))
def test_provider_failures_have_their_own_type(_get, client, outcome, message):
    """Callers must be able to tell "fix your provider" from "bad page"."""
    with patch("core.llm.requests.post", **outcome):
        with pytest.raises(LLMError, match=message):
            client.generate_json("prompt")


def _completion(content='{"ok": true}'):
    return Mock(
        status_code=200,
        json=Mock(return_value={"choices": [{"message": {"content": content}}]}),
    )


def _limited(**headers):
    headers = {name.replace("_", "-"): value for name, value in headers.items()}
    # requests exposes headers case-insensitively, whatever the provider sends.
    return Mock(status_code=429, text="slow", headers=CaseInsensitiveDict(headers))


@patch("core.llm.time.sleep")
@patch("core.llm.requests.post")
class TestCloudRateLimit:
    """#17: the free tier's token window resets within a minute."""

    @pytest.mark.parametrize(
        "headers, seconds",
        [
            ({"retry_after": "7"}, 7),
            ({"Retry_After": "0"}, 0),
            ({"x_ratelimit_reset_tokens": "20.865s"}, 20.865),
            ({"x_ratelimit_reset_tokens": "450ms"}, 0.45),
            ({"x_ratelimit_reset_tokens": "1m0s"}, 60),
            ({"x_ratelimit_reset_tokens": "1m"}, 60),
            ({"x_ratelimit_reset_tokens": " 12.5 "}, 12.5),
            ({"retry_after": "3", "x_ratelimit_reset_tokens": "50s"}, 3),
            # An HTTP date is not a duration; the token window still answers.
            (
                {
                    "retry_after": "Wed, 21 Oct 2026 07:28:00 GMT",
                    "x_ratelimit_reset_tokens": "2s",
                },
                2,
            ),
        ],
    )
    def test_waits_for_the_window_and_retries(self, post, sleep, headers, seconds):
        post.side_effect = [_limited(**headers), _completion()]
        assert CloudLLMClient(api_key="k").generate_json("prompt") == {"ok": True}
        sleep.assert_called_once_with(pytest.approx(seconds))
        assert post.call_count == 2
        assert post.call_args_list[0] == post.call_args_list[1]

    @pytest.mark.parametrize(
        "headers",
        [
            {},
            {"x_ratelimit_reset_tokens": ""},
            {"x_ratelimit_reset_tokens": "soon"},
            {"x_ratelimit_reset_tokens": "nan"},
            {"retry_after": "inf"},
            {"retry_after": "-5"},
            {"retry_after": "1e1"},
            {"x_ratelimit_reset_tokens": "1m2.5s"},  # 62.5 s: above the cap
            {"retry_after": "61"},
            {"retry_after": "86400", "x_ratelimit_reset_tokens": "1s"},
            {"x_ratelimit_reset_tokens": "2h3m"},
            {"retry_after": "9" * 400},
        ],
    )
    def test_unknown_or_long_reset_fails_at_once(self, post, sleep, headers):
        post.return_value = _limited(**headers)
        with pytest.raises(Exception, match="rate limit hit. Wait for the quota"):
            CloudLLMClient(api_key="k").generate_json("prompt")
        sleep.assert_not_called()
        post.assert_called_once()

    def test_second_limit_is_final(self, post, sleep):
        post.return_value = _limited(retry_after="1")
        with pytest.raises(Exception, match="rate limit hit"):
            CloudLLMClient(api_key="k").generate_json("prompt")
        sleep.assert_called_once_with(1)
        assert post.call_count == 2

    def test_error_after_the_wait_is_reported_as_itself(self, post, sleep):
        post.side_effect = [_limited(retry_after="1"), Mock(status_code=401)]
        with pytest.raises(Exception, match="API key rejected"):
            CloudLLMClient(api_key="k").generate_text("prompt")

    def test_wait_is_logged_without_prompt_or_key(self, post, sleep, caplog):
        post.side_effect = [_limited(retry_after="5"), _completion()]
        with caplog.at_level(logging.INFO, logger="core.llm"):
            CloudLLMClient(api_key="synthetic-key").generate_text("private prompt")
        assert "5" in caplog.text
        assert "private prompt" not in caplog.text
        assert "synthetic-key" not in caplog.text


@patch("core.llm.requests.get")
@patch("core.llm.requests.post")
class TestCloudModelDrift:
    """#17: providers retire models; the error names what to pick instead."""

    def _error(self, client):
        with pytest.raises(Exception, match="'gone' not available") as caught:
            client.generate_text("prompt")
        return str(caught.value)

    @pytest.mark.parametrize(
        "status, body",
        [
            (404, "not found"),
            # What Groq answers once a retired model has been shut down.
            (400, '{"error": {"code": "model_decommissioned"}}'),
        ],
    )
    def test_retired_model_error_lists_current_chat_models(
        self, post, get, status, body
    ):
        post.return_value = Mock(status_code=status, text=body)
        ids = [
            "whisper-large-v3",
            "openai/gpt-oss-safeguard-20b",
            "meta-llama/llama-prompt-guard-2-22m",
            "playai-tts",
            "qwen/qwen3.8-27b",
        ]
        get.return_value = Mock(
            status_code=200, json=Mock(return_value={"data": [{"id": i} for i in ids]})
        )
        client = CloudLLMClient(api_key="k", model="gone")
        message = self._error(client)
        assert (
            "Currently available: openai/gpt-oss-safeguard-20b, qwen/qwen3.8-27b"
            in message
        )
        for other in ("whisper", "prompt-guard", "tts"):
            assert other not in message
        assert client.model == "gone"  # never switched behind the user's back
        post.assert_called_once()

    @pytest.mark.parametrize("ids", [None, [], ["whisper-large-v3"], [None, 7]])
    def test_error_stays_actionable_when_no_model_can_be_named(self, post, get, ids):
        post.return_value = Mock(status_code=404, text="not found")
        if ids is None:
            get.side_effect = OSError("no network")
        else:
            get.return_value = Mock(
                status_code=200,
                json=Mock(return_value={"data": [{"id": i} for i in ids]}),
            )
        message = self._error(CloudLLMClient(api_key="k", model="gone"))
        assert "pick a current one" in message
        assert "Currently available" not in message

    def test_long_catalogue_is_shortened(self, post, get):
        post.return_value = Mock(status_code=404, text="not found")
        get.return_value = Mock(
            status_code=200,
            json=Mock(return_value={"data": [{"id": f"m{i:03}"} for i in range(300)]}),
        )
        message = self._error(CloudLLMClient(api_key="k", model="gone"))
        assert "m014 and 285 more" in message
        assert "m015" not in message


class TestLocalLLMClient:
    """Test suite for LocalLLMClient"""

    def test_initialization(self):
        """Test LLM client initialization with default parameters"""
        client = LocalLLMClient()
        assert client.base_url == "http://localhost:11434"
        assert client.model == "llama3.1:8b"
        assert client.timeout == 120

    def test_custom_initialization(self):
        """Test LLM client initialization with custom parameters"""
        client = LocalLLMClient(base_url="http://custom:8000", model="mistral:7b")
        assert client.base_url == "http://custom:8000"
        assert client.model == "mistral:7b"

    @patch("core.llm.requests.get")
    def test_check_connection_success(self, mock_get):
        """Test successful connection check"""
        mock_response = Mock()
        mock_response.status_code = 200
        mock_get.return_value = mock_response

        client = LocalLLMClient()
        assert client.check_connection() is True

    @patch("core.llm.requests.get")
    def test_check_connection_failure(self, mock_get):
        """Test failed connection check"""
        mock_get.side_effect = Exception("Connection refused")

        client = LocalLLMClient()
        assert client.check_connection() is False

    def test_clean_json_response_basic(self):
        """Test basic JSON response cleaning"""
        client = LocalLLMClient()
        response = '{"key": "value"}'
        cleaned = client._clean_json_response(response)
        assert cleaned == '{"key": "value"}'

    def test_clean_json_response_with_markdown(self):
        """Test JSON response cleaning with markdown code blocks"""
        client = LocalLLMClient()
        response = '```json\n{"key": "value"}\n```'
        cleaned = client._clean_json_response(response)
        assert cleaned == '{"key": "value"}'

    def test_clean_json_response_with_preamble(self):
        """Test JSON response cleaning with preamble text"""
        client = LocalLLMClient()
        response = 'Here\'s the JSON: {"key": "value"}'
        cleaned = client._clean_json_response(response)
        assert cleaned == '{"key": "value"}'

    def test_clean_json_response_no_json(self):
        """Test JSON response cleaning with no JSON object"""
        client = LocalLLMClient()
        response = "This is just text"
        with pytest.raises(ValueError, match="No JSON object found"):
            client._clean_json_response(response)

    @patch("core.llm.requests.get")
    def test_list_models(self, mock_get):
        """Test listing available models"""
        mock_response = Mock()
        mock_response.status_code = 200
        mock_response.json.return_value = {
            "models": [{"name": "llama3.1:8b"}, {"name": "mistral:7b"}]
        }
        mock_get.return_value = mock_response

        client = LocalLLMClient()
        models = client.list_models()
        assert len(models) == 2
        assert "llama3.1:8b" in models
        assert "mistral:7b" in models

    @pytest.mark.parametrize(
        "text",
        [
            "Built templates using } and { markers.",
            'Escaped quote: " and brace: }',
            "Nested-looking text: {not a nested object}",
        ],
    )
    def test_json_cleaner_preserves_braces_inside_strings(self, text):
        payload = {"summary": text, "projects": [{"name": "Parser"}]}
        response = f"Here is the JSON: {json.dumps(payload)}\nDone."
        client = LocalLLMClient()
        assert json.loads(client._clean_json_response(response)) == payload

    @pytest.mark.parametrize("retry_budget", [0, -1, True, 1.5])
    def test_rejects_invalid_retry_budget_before_inference(self, retry_budget):
        client = LocalLLMClient()
        with patch.object(client, "generate_text") as generate:
            with pytest.raises(ValueError, match="positive integer"):
                client.generate_json("prompt", max_retries=retry_budget)
        generate.assert_not_called()

    @pytest.mark.parametrize(
        "invalid", ["no structured response", "{broken}", '[{"name": "wrong root"}]']
    )
    @patch("core.llm.time.sleep")
    def test_retries_unusable_json_and_returns_next_object(self, sleep, invalid):
        client = LocalLLMClient()
        with patch.object(
            client, "generate_text", side_effect=[invalid, '{"name": "Alex"}']
        ) as generate:
            assert client.generate_json("prompt") == {"name": "Alex"}
        assert generate.call_count == 2
        assert generate.call_args_list[1].kwargs["temperature"] == pytest.approx(0.15)
        sleep.assert_called_once_with(1)

    @patch("core.llm.time.sleep")
    def test_invalid_json_exhausts_budget_without_returning_none(self, sleep):
        client = LocalLLMClient()
        with patch.object(client, "generate_text", return_value="not JSON") as generate:
            with pytest.raises(
                Exception, match="Failed to parse JSON after 2 attempts"
            ):
                client.generate_json("prompt")
        assert generate.call_count == 2
        sleep.assert_called_once()
