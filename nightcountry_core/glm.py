from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen


class GLMError(RuntimeError):
    """A safe, user-facing model configuration or request error."""


class GLMClient:
    """Minimal OpenAI-compatible client for the GLM Coding Plan endpoint."""

    def __init__(
        self,
        *,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float = 60,
    ) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("GLM_API_KEY", "")
        self.base_url = (
            base_url or os.environ.get(
                "GLM_BASE_URL", "https://open.bigmodel.cn/api/coding/paas/v4"
            )
        ).rstrip("/")
        self.model = model or os.environ.get("GLM_MODEL", "glm-5.4")
        self.timeout = timeout

    @property
    def is_configured(self) -> bool:
        return bool(self.api_key)

    def generate_json(self, *, system_prompt: str, user_prompt: str) -> dict[str, object]:
        if not self.api_key:
            raise GLMError("Set GLM_API_KEY in the server environment to enable agent turns.")
        endpoint = self._chat_completions_url()
        body = json.dumps(
            {
                "model": self.model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            }
        ).encode("utf-8")
        request = Request(
            endpoint,
            data=body,
            headers={
                "Authorization": f"Bearer {self.api_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urlopen(request, timeout=self.timeout) as response:
                raw=response.read(512*1024+1)
                if len(raw)>512*1024:
                    raise GLMError("GLM response exceeds the response byte limit.")
                payload = json.loads(raw.decode("utf-8"))
        except HTTPError as error:
            error.close()
            raise GLMError(f"GLM endpoint returned HTTP {error.code}.") from None
        except (URLError, TimeoutError, OSError):
            raise GLMError("Could not reach the configured GLM endpoint.") from None
        except (UnicodeDecodeError, json.JSONDecodeError):
            raise GLMError("GLM endpoint returned an unreadable response.") from None

        try:
            content = payload["choices"][0]["message"]["content"]
        except (KeyError, IndexError, TypeError):
            raise GLMError("GLM endpoint response did not contain a chat completion.") from None
        if isinstance(content, list):
            content = "".join(
                str(part.get("text", "")) if isinstance(part, dict) else str(part)
                for part in content
            )
        if not isinstance(content, str):
            raise GLMError("GLM endpoint returned a non-text completion.")
        return self._parse_json(content)

    def _chat_completions_url(self) -> str:
        parsed = urlparse(self.base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise GLMError("GLM_BASE_URL must be an HTTP(S) endpoint URL.")
        if self.base_url.endswith("/chat/completions"):
            return self.base_url
        return f"{self.base_url}/chat/completions"

    @staticmethod
    def _parse_json(content: str) -> dict[str, object]:
        candidate = content.strip()
        if candidate.startswith("```"):
            candidate = candidate.split("\n", 1)[-1]
            if candidate.endswith("```"):
                candidate = candidate[:-3].strip()
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            raise GLMError("GLM response was not valid JSON.") from None
        if not isinstance(value, dict):
            raise GLMError("GLM response must be a JSON object.")
        return value
