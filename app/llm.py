"""Minimal client for OpenAI-compatible chat completion APIs (Mistral, Ollama, ...).

Only the standard library is used. The provider is chosen with environment
variables (see env.example): base URL, API key and model.
"""

import json
import logging
import socket
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.eu.mistral.ai/v1"
DEFAULT_MODEL = "mistral-small-latest"
DEFAULT_TIMEOUT = 20
# Gunicorn kills a request after 30 s, so the LLM call must finish well before.
MAX_TIMEOUT = 25


class LLMError(Exception):
    """The provider could not be reached or answered with an error."""


class LLMTimeout(LLMError):
    """The provider took longer than the configured timeout."""


class LLMBadResponse(LLMError):
    """The provider answered, but not with the JSON object we asked for."""


class LLMClient:
    def __init__(self, base_url, api_key, model, timeout=DEFAULT_TIMEOUT):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.model = model
        self.timeout = max(1, min(float(timeout), MAX_TIMEOUT))

    @classmethod
    def from_settings(cls, base_url, api_key, model, timeout):
        """Build a client, or return None when no API key is configured."""
        if not api_key:
            return None
        return cls(base_url or DEFAULT_BASE_URL, api_key, model or DEFAULT_MODEL, timeout or DEFAULT_TIMEOUT)

    def complete_json(self, system, user, schema, schema_name="result"):
        """Ask for a JSON object that follows `schema` and return it as a dict."""
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": 1500,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user},
            ],
            "response_format": {
                "type": "json_schema",
                "json_schema": {"name": schema_name, "schema": schema, "strict": True},
            },
        }
        request = urllib.request.Request(
            f"{self.base_url}/chat/completions",
            data=json.dumps(payload).encode("utf-8"),
            method="POST",
            headers={
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Authorization": f"Bearer {self.api_key}",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read()[:500].decode("utf-8", "replace")
            log.error("LLM provider returned HTTP %s: %s", exc.code, detail)
            raise LLMError(f"http_{exc.code}") from exc
        except (TimeoutError, socket.timeout) as exc:
            raise LLMTimeout("timeout") from exc
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, (TimeoutError, socket.timeout)):
                raise LLMTimeout("timeout") from exc
            log.error("LLM provider unreachable: %s", exc.reason)
            raise LLMError("unreachable") from exc
        except OSError as exc:
            log.error("LLM request failed: %s", exc)
            raise LLMError("network") from exc
        return parse_completion(raw)


def _strip_code_fence(text):
    text = text.strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[1] if "\n" in text else ""
        if text.rstrip().endswith("```"):
            text = text.rstrip()[:-3]
    return text.strip()


def parse_completion(raw):
    """Extract the JSON object from a chat completion response body."""
    try:
        body = json.loads(raw)
        content = body["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise LLMBadResponse("unexpected_body") from exc
    if isinstance(content, list):  # some providers return content parts
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    if not isinstance(content, str):
        raise LLMBadResponse("no_content")
    try:
        result = json.loads(_strip_code_fence(content))
    except ValueError as exc:
        log.warning("LLM answered with non-JSON content: %.200s", content)
        raise LLMBadResponse("not_json") from exc
    if not isinstance(result, dict):
        raise LLMBadResponse("not_object")
    return result
