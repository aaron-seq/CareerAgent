"""
LLM clients: Ollama for local inference, plus an OpenAI-compatible cloud
client for hosted free tiers.
Handles JSON parsing, retries, and streaming
"""

import json
import logging
import os
import re
import time
from typing import Any, Dict, Mapping, Optional, Type

import requests
from pydantic import BaseModel

logger = logging.getLogger(__name__)


class LLMError(Exception):
    """The model or its provider failed. The message can hold technical detail."""


class LLMAdvice(LLMError):
    """A failure worded for the person using the app: show the message as it is."""


class LocalLLMClient:
    """Client for interacting with Ollama local LLM"""

    def __init__(self, base_url: Optional[str] = None, model: Optional[str] = None):
        self.base_url = (
            base_url or os.getenv("OLLAMA_BASE_URL") or "http://localhost:11434"
        ).rstrip("/")
        self.model = model or os.getenv("OLLAMA_MODEL") or "llama3.1:8b"
        self.timeout = 120  # 2 minutes for large responses

    def check_connection(self) -> bool:
        """Check if Ollama is running"""
        try:
            response = requests.get(f"{self.base_url}/api/version", timeout=5)
            return response.status_code == 200
        except Exception:
            return False

    def list_models(self) -> list:
        """List available models"""
        try:
            response = requests.get(f"{self.base_url}/api/tags", timeout=5)
            if response.status_code == 200:
                data = response.json()
                return [model["name"] for model in data.get("models", [])]
            return []
        except Exception:
            return []

    def check_model_availability(self, model_name: str) -> bool:
        """Check if a specific model is available locally"""
        available_models = self.list_models()
        # Check for exact match or match with :latest
        if model_name in available_models:
            return True
        if f"{model_name}:latest" in available_models:
            return True
        return False

    def generate_text(
        self, prompt: str, temperature: float = 0.7, max_tokens: int = 2000
    ) -> str:
        """Generate text response from LLM"""
        try:
            response = requests.post(
                f"{self.base_url}/api/generate",
                json={
                    "model": self.model,
                    "prompt": prompt,
                    "stream": False,
                    "format": "json",
                    "options": {
                        "temperature": temperature,
                        "num_predict": max_tokens,
                    },
                },
                timeout=self.timeout,
            )

            if response.status_code == 200:
                result = response.json()
                return result.get("response", "").strip()
            else:
                if response.status_code == 404:
                    raise LLMAdvice(
                        f"Model '{self.model}' not found. Please run `ollama pull {self.model}` in terminal."
                    )
                raise Exception(f"Ollama API error: {response.status_code}")

        except requests.exceptions.Timeout:
            raise LLMAdvice(
                "LLM request timed out. Try a smaller model or reduce prompt size."
            )
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(f"LLM generation failed: {str(e)}")

    def generate_json(
        self, prompt: str, temperature: float = 0.3, max_retries: int = 2
    ) -> Dict[str, Any]:
        """Generate JSON response with automatic parsing and retry logic"""

        if (
            not isinstance(max_retries, int)
            or isinstance(max_retries, bool)
            or max_retries < 1
        ):
            raise ValueError("max_retries must be a positive integer.")

        for attempt in range(max_retries):
            try:
                # Add JSON formatting instruction
                json_prompt = f"{prompt}\n\nIMPORTANT: Return ONLY valid JSON, no markdown, no explanations."

                # Generate response
                response_text = self.generate_text(
                    json_prompt, temperature=temperature, max_tokens=3000
                )

                # Clean response (remove markdown code blocks if present)
                cleaned = self._clean_json_response(response_text)

                # Parse JSON
                parsed = json.loads(cleaned)
                if not isinstance(parsed, dict):
                    raise ValueError("Expected a JSON object from the model.")
                return parsed

            except ValueError:
                # Model output may contain a resume, contact data, or credentials.
                logger.warning(
                    "Model returned invalid JSON (attempt %s/%s)",
                    attempt + 1,
                    max_retries,
                )
                if attempt < max_retries - 1:
                    # Retry with stricter prompt
                    time.sleep(1)
                    temperature *= (
                        0.5  # Lower temperature for more deterministic output
                    )
                    continue
            except LLMError:
                raise
            except Exception as e:
                raise LLMError(f"LLM JSON generation failed: {str(e)}")

        raise Exception(f"Failed to parse JSON after {max_retries} attempts.")

    def _clean_json_response(self, response: str) -> str:
        """Enhanced JSON extraction with better error handling"""
        response = response.strip()

        # Remove common preambles
        preambles = ["here's the json:", "here is the json:", "json:", "output:"]
        for pre in preambles:
            if response.lower().startswith(pre):
                response = response[len(pre) :].strip()

        # Remove markdown code blocks (more robust)
        if "```" in response:
            # Extract content between first and last ```
            parts = response.split("```")
            if len(parts) >= 3:
                # Take the middle part (between first and last ```)
                response = parts[1]
                # Remove language identifier (json, JSON, etc.)
                if response.strip().lower().startswith(("json")):
                    response = response.strip()[4:].strip()

        # Locate the response envelope, then let the JSON decoder handle quoted
        # braces and escapes. Counting braces truncates valid strings such as
        # {"summary": "Built a template using } and { markers"}.
        start = response.find("{")
        if start == -1:
            raise ValueError("No JSON object found in response")
        array_start = response.find("[")
        if 0 <= array_start < start:
            raise ValueError("Expected a JSON object, not an array.")
        parsed, end = json.JSONDecoder().raw_decode(response[start:])
        if not isinstance(parsed, dict):
            raise ValueError("Expected a JSON object from the model.")
        return response[start : start + end]

    def generate_with_schema(
        self, prompt: str, schema_model: Type[BaseModel], temperature: float = 0.3
    ) -> BaseModel:
        """Generate response and validate against Pydantic schema"""
        json_response = self.generate_json(prompt, temperature)

        try:
            validated = schema_model(**json_response)
            return validated
        except Exception as e:
            raise Exception(
                f"Response validation failed: {str(e)}\nResponse: {json_response}"
            )


# Default free-tier cloud endpoint. Groq is OpenAI-compatible and serves the
# same Llama family the local prompts are tuned for, so behaviour carries over.
GROQ_BASE_URL = "https://api.groq.com/openai/v1"
# Verified live against GET /openai/v1/models on 2026-08-27. Groq retires
# models without notice -- llama-3.3-70b-versatile was the previous default
# and every Llama chat model has since been withdrawn, which broke the whole
# cloud path. Re-check this list before assuming a failure is a bug.
GROQ_DEFAULT_MODEL = "openai/gpt-oss-120b"

# The free tier's token window is one minute, so a longer wait means another
# quota (per day) ran out, and nobody should watch a spinner for that.
MAX_RATE_LIMIT_WAIT = 60.0
_DURATION = re.compile(r"(?:([0-9.]+)h)?(?:([0-9.]+)m)?(?:([0-9.]+)s)?(?:([0-9.]+)ms)?")
# /models also lists speech and classifier models that cannot chat.
_NON_CHAT_MODELS = ("whisper", "prompt-guard", "tts", "embed")
_MAX_LISTED_MODELS = 15


def _parse_duration(value: str) -> Optional[float]:
    """Seconds in ``20.865s``, ``1m2.5s``, ``450ms`` or plain ``12``, else None."""
    value = value.strip()
    match = _DURATION.fullmatch(
        value if value.endswith(("h", "m", "s")) else f"{value}s"
    )
    if match is None or not any(match.groups()):
        return None
    try:
        hours, minutes, seconds, millis = (float(part or 0) for part in match.groups())
    except ValueError:  # "1.2.3s"
        return None
    return hours * 3600 + minutes * 60 + seconds + millis / 1000


def _rate_limit_wait(headers: Mapping[str, str]) -> Optional[float]:
    """Seconds until a 429 clears, or None when unknown or too long to wait."""
    for name in ("retry-after", "x-ratelimit-reset-tokens"):
        delay = _parse_duration(headers.get(name) or "")
        if delay is not None:
            return delay if delay <= MAX_RATE_LIMIT_WAIT else None
    return None


class CloudLLMClient(LocalLLMClient):
    """OpenAI-compatible cloud client (Groq free tier by default).

    PRIVACY: unlike LocalLLMClient this sends prompt content off-machine.
    CLAUDE.md reserves cloud inference for non-PII work; using it for CV
    parsing or draft generation means resume data leaves the device.

    Only the three HTTP-touching methods differ from the Ollama client; the
    JSON cleaning, retry, and schema-validation logic is inherited unchanged.
    """

    def __init__(
        self,
        api_key: str,
        base_url: str = GROQ_BASE_URL,
        model: str = GROQ_DEFAULT_MODEL,
    ):
        if not api_key or not api_key.strip():
            raise ValueError(
                "No API key. Set GROQ_API_KEY in .env (get one free at "
                "https://console.groq.com/keys)."
            )
        super().__init__(base_url=base_url.rstrip("/"), model=model)
        self.api_key = api_key.strip()

    @property
    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.api_key}"}

    def _fetch_models(self) -> Optional[list]:
        """GET /models -> model ids, or None if unreachable/key rejected.

        None and [] mean different things here: None is "couldn't ask",
        [] is "asked, key has no models".
        """
        try:
            response = requests.get(
                f"{self.base_url}/models", headers=self._headers, timeout=10
            )
            if response.status_code == 200:
                return [m["id"] for m in response.json().get("data", [])]
        except Exception:
            pass
        return None

    def check_connection(self) -> bool:
        """Verify the endpoint is reachable and the key is accepted"""
        return self._fetch_models() is not None

    def list_models(self) -> list:
        """List models the key has access to"""
        return self._fetch_models() or []

    def _available_models_hint(self) -> str:
        """Name the models to pick from, or "" when they cannot be fetched."""
        models = sorted(
            model
            for model in self.list_models()
            if isinstance(model, str)
            and not any(kind in model.lower() for kind in _NON_CHAT_MODELS)
        )
        if not models:
            return ""
        hint = ", ".join(models[:_MAX_LISTED_MODELS])
        if len(models) > _MAX_LISTED_MODELS:
            hint += f" and {len(models) - _MAX_LISTED_MODELS} more"
        return f" Currently available: {hint}."

    def _post_chat(
        self, prompt: str, temperature: float, max_tokens: int
    ) -> requests.Response:
        return requests.post(
            f"{self.base_url}/chat/completions",
            json={
                "model": self.model,
                "messages": [{"role": "user", "content": prompt}],
                "temperature": temperature,
                "max_tokens": max_tokens,
                "response_format": {"type": "json_object"},
            },
            headers=self._headers,
            timeout=self.timeout,
        )

    def generate_text(
        self, prompt: str, temperature: float = 0.7, max_tokens: int = 2000
    ) -> str:
        """Generate text via the chat-completions endpoint.

        JSON mode mirrors the Ollama client's hardcoded `format: json`. Every
        caller reaches this through generate_json(), whose prompt already
        contains the word "json" that OpenAI-compatible JSON mode requires.

        A 429 that announces a reset within MAX_RATE_LIMIT_WAIT is waited out
        once; any other rate limit is reported immediately.
        """
        try:
            response = self._post_chat(prompt, temperature, max_tokens)
            if response.status_code == 429:
                delay = _rate_limit_wait(response.headers)
                if delay is not None:
                    logger.info("Rate limited; retrying once in %.1f s", delay)
                    time.sleep(delay)
                    response = self._post_chat(prompt, temperature, max_tokens)

            if response.status_code == 200:
                result = response.json()
                return result["choices"][0]["message"]["content"].strip()
            if response.status_code == 401:
                raise LLMAdvice("API key rejected. Check GROQ_API_KEY in .env.")
            if response.status_code == 404:
                raise LLMAdvice(
                    f"Model '{self.model}' not available on this endpoint. "
                    "Cloud providers retire models; pick a current one."
                    + self._available_models_hint()
                )
            if response.status_code == 429:
                raise LLMAdvice(
                    "Free-tier rate limit hit. Wait for the quota window to "
                    "reset, or switch to a local Ollama model."
                )
            raise Exception(
                f"Cloud API error {response.status_code}: {response.text[:200]}"
            )

        except requests.exceptions.Timeout:
            raise LLMAdvice(
                "LLM request timed out. Try a smaller model or reduce prompt size."
            )
        except LLMError:
            raise
        except Exception as e:
            raise LLMError(f"LLM generation failed: {str(e)}")
