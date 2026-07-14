"""
NVIDIA NIM API Client with Rate Limiting

OpenAI-compatible client for NIM endpoints with:
- RPM rate limiting with buffer
- Exponential backoff + jitter retry
- Checkpoint-friendly stateless calls
"""

import os
import time
import logging
from dataclasses import dataclass, field
from typing import Optional, Dict, Any, List

import requests
from openai import OpenAI, RateLimitError as OpenAIRateLimitError, APITimeoutError, APIConnectionError, InternalServerError
from tenacity import retry, stop_after_attempt, wait_exponential_jitter, retry_if_exception_type

logger = logging.getLogger(__name__)


class RateLimitError(Exception):
    """Raised when rate limit is hit and retries exhausted."""
    pass


@dataclass
class NIMModelConfig:
    """Configuration for a NIM model."""
    model_id: str
    temperature: float = 0.7
    max_tokens: int = 8192
    rpm_limit: int = 60
    rpm_buffer: float = 0.8
    timeout_sec: int = 120
    extra_body: Dict[str, Any] = field(default_factory=dict)


class RateLimiter:
    """
    Token bucket rate limiter for RPM (requests per minute).
    Thread-safe.
    """

    def __init__(self, rpm: int, buffer: float = 0.8):
        """
        rpm: maximum requests per minute (from provider)
        buffer: safety factor, actual limit = rpm * buffer (e.g., 0.8 = 80%)
        """
        self.max_tokens = rpm * buffer
        self.tokens = self.max_tokens
        self.rate_per_sec = (rpm * buffer) / 60.0
        self.last_update = time.monotonic()
        self._lock = __import__('threading').Lock()

    def acquire(self, tokens: int = 1) -> float:
        """
        Block until tokens available. Returns wait time in seconds.
        """
        with self._lock:
            now = time.monotonic()
            elapsed = now - self.last_update
            self.tokens = min(self.max_tokens, self.tokens + elapsed * self.rate_per_sec)
            self.last_update = now

            if self.tokens >= tokens:
                self.tokens -= tokens
                return 0.0

            # Need to wait
            deficit = tokens - self.tokens
            wait_time = deficit / self.rate_per_sec
            self.tokens = 0
            self.last_update = now + wait_time
            return wait_time

    def wait_if_needed(self, tokens: int = 1):
        wait = self.acquire(tokens)
        if wait > 0:
            logger.debug(f"Rate limit: waiting {wait:.2f}s")
            time.sleep(wait)


class NIMClient:
    """
    Wrapper around OpenAI client for NIM endpoints.
    Handles rate limiting, retries, and response parsing.
    """

    def __init__(
        self,
        model_config: NIMModelConfig,
        rate_limiter: RateLimiter,
        system_prompt: str = "",
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
    ):
        self.model_config = model_config
        self.rate_limiter = rate_limiter
        self.system_prompt = system_prompt

        # Resolve credentials
        api_key = api_key or os.getenv("NVIDIA_API_KEY")
        if not api_key:
            raise ValueError("NVIDIA_API_KEY not provided or in environment")

        base_url = base_url or "https://integrate.api.nvidia.com/v1"

        self.client = OpenAI(
            api_key=api_key,
            base_url=base_url,
            timeout=model_config.timeout_sec,
        )

    @retry(
        wait=wait_exponential_jitter(initial=1, max=30),
        stop=stop_after_attempt(3),
        retry=retry_if_exception_type((RateLimitError, requests.RequestException, OpenAIRateLimitError, APITimeoutError, APIConnectionError, InternalServerError)),
        reraise=True,
    )
    def _call_with_retry(self, messages: List[Dict[str, str]], **kwargs) -> Any:
        """Make the actual API call with retry logic."""
        # Rate limit
        self.rate_limiter.wait_if_needed()

        # Build request
        request_kwargs = {
            "model": self.model_config.model_id,
            "messages": messages,
            "temperature": kwargs.get("temperature", self.model_config.temperature),
            "max_tokens": kwargs.get("max_tokens", self.model_config.max_tokens),
        }

        # Add extra_body if configured
        if self.model_config.extra_body:
            request_kwargs["extra_body"] = self.model_config.extra_body

        response = self.client.chat.completions.create(**request_kwargs)
        return response

    def generate(
        self,
        user_prompt: str,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
    ) -> str:
        """
        Generate a completion for the given user prompt.
        Returns the raw text content.
        """
        messages = []
        if self.system_prompt:
            messages.append({"role": "system", "content": self.system_prompt})
        messages.append({"role": "user", "content": user_prompt})

        response = self._call_with_retry(
            messages,
            temperature=temperature,
            max_tokens=max_tokens,
        )

        return response.choices[0].message.content or ""

    def generate_structured(
        self,
        user_prompt: str,
        schema: Dict[str, Any],
        temperature: Optional[float] = None,
    ) -> Dict[str, Any]:
        """
        Generate structured output using JSON schema (if supported by model).
        Falls back to parsing JSON from text response.
        """
        # Add schema instruction to prompt
        schema_prompt = f"{user_prompt}\n\nOutput MUST be valid JSON matching this schema:\n{json.dumps(schema)}"
        raw = self.generate(schema_prompt, temperature=temperature or 0.1)

        # Try to extract JSON
        import json
        try:
            start = raw.index("{")
            end = raw.rindex("}") + 1
            return json.loads(raw[start:end])
        except (ValueError, json.JSONDecodeError) as e:
            logger.warning(f"Failed to parse structured output: {e}")
            return {"raw_response": raw, "parse_error": str(e)}

    def update_system_prompt(self, new_prompt: str):
        """Update the system prompt for subsequent calls."""
        self.system_prompt = new_prompt


import json