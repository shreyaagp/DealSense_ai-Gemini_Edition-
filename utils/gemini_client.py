"""
Reusable Google Gemini service used by both the simulation and evaluation engines.
"""

import os
import random
import time
from typing import List, Optional, Tuple

import httpx
from google import genai
from google.genai import errors, types

DEFAULT_MODEL = "gemini-3.8-flash"
TRANSIENT_CODES = {408, 429, 500, 502, 503, 504}


class GeminiError(Exception):
    """A user-safe error: the message never contains the API key."""


def get_api_key() -> str:
    return os.getenv("GEMINI_API_KEY", "").strip()


def get_model_name() -> str:
    return os.getenv("GEMINI_MODEL", "").strip() or DEFAULT_MODEL


class GeminiService:
    def __init__(self, api_key: Optional[str] = None, model: Optional[str] = None,
                 client=None, max_retries: int = 3, timeout_seconds: int = 60,
                 sleep=time.sleep):
        self.api_key = api_key if api_key is not None else get_api_key()
        self.model = model or get_model_name()
        self.max_retries = max_retries
        self.timeout_seconds = timeout_seconds
        self._client = client
        self._sleep = sleep

    @property
    def client(self):
        """Created lazily so the app can start and explain a missing key."""
        if self._client is None:
            if not self.api_key:
                raise GeminiError("GEMINI_API_KEY is not set. Add it to your .env file and restart the app.")
            self._client = genai.Client(
                api_key=self.api_key,
                http_options=types.HttpOptions(timeout=self.timeout_seconds * 1000),
            )
        return self._client

    def _config(self, system_instruction: str, max_output_tokens: int,
                temperature: float, thinking_level: str, json_mode: bool):
        kwargs = {"system_instruction": system_instruction, "max_output_tokens": max_output_tokens}
        # Gemini 3+ replaces temperature with thinking_level; 2.x rejects thinking_level.
        if self.model.startswith(("gemini-3", "gemini-4")):
            kwargs["thinking_config"] = types.ThinkingConfig(thinking_level=thinking_level)
        else:
            kwargs["temperature"] = temperature
        if json_mode:
            kwargs["response_mime_type"] = "application/json"
        return types.GenerateContentConfig(**kwargs)

    def generate(self, system_instruction: str, turns: List[Tuple[str, str]],
                 max_output_tokens: int = 2048, temperature: float = 0.7,
                 thinking_level: str = "low", json_mode: bool = False) -> str:
        """turns is a list of (role, text) with role 'user' or 'assistant'."""
        contents = [
            types.Content(role="model" if role == "assistant" else "user",
                          parts=[types.Part.from_text(text=text)])
            for role, text in turns
        ]
        config = self._config(system_instruction, max_output_tokens, temperature, thinking_level, json_mode)
        client = self.client

        for attempt in range(self.max_retries + 1):
            try:
                response = client.models.generate_content(model=self.model, contents=contents, config=config)
                text = (response.text or "").strip()
                if not text:
                    raise GeminiError("Gemini returned an empty response (it may have been blocked or cut off).")
                return text
            except GeminiError:
                raise
            except errors.APIError as e:
                if e.code not in TRANSIENT_CODES or attempt == self.max_retries:
                    raise GeminiError(self._describe(e.code)) from None
            except (httpx.TimeoutException, httpx.TransportError):
                if attempt == self.max_retries:
                    raise GeminiError("Could not reach Gemini (network error or timeout). Please try again.") from None
            except Exception as e:
                raise GeminiError(f"Unexpected Gemini client error ({type(e).__name__}).") from None
            self._sleep(2 ** attempt + random.random())

    def _describe(self, code: int) -> str:
        messages = {
            400: "Gemini rejected the request (400). Check that your API key is valid and the model supports these settings.",
            401: "Gemini authentication failed. Check GEMINI_API_KEY.",
            403: "Gemini denied access. Check your API key's permissions.",
            404: f"Model '{self.model}' is not available. Change GEMINI_MODEL in .env.",
            429: "Gemini rate limit or quota reached. Wait a little, then try again.",
        }
        return messages.get(code, f"Gemini is temporarily unavailable (HTTP {code}). Please try again.")
