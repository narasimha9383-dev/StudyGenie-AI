"""
StudyGenie AI - Qwen LLM Service

Architecture:
    RAGService -> LLMService -> LocalLLMProvider (Qwen)

Responsibilities:
    - Prompt validation & message construction
    - In-process Python transformers Qwen inference
    - Optional OpenAI-compatible local Qwen HTTP endpoint
    - Timeout & health checks
"""

from __future__ import annotations

import json
import logging
import os
import re
import socket
import threading
import time
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, urlopen

from dotenv import load_dotenv
from tenacity import (retry, retry_if_exception, stop_after_attempt, wait_exponential)

_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
load_dotenv(_ENV_PATH if _ENV_PATH.exists() else None, override=False)

logger = logging.getLogger(__name__)

# Exceptions

class LLMConfigurationError(RuntimeError):
    """Raised when the LLM configuration is invalid."""

class LLMGenerationError(RuntimeError):
    """Raised when LLM generation fails."""

    def __init__(
        self,
        message: str,
        *,
        unavailable: bool = False,
        timeout: bool = False,
        no_retry: bool = False,
    ) -> None:
        super().__init__(message)

        self.unavailable = unavailable
        self.timeout = timeout
        self.no_retry = no_retry

# Helpers

def _env_bool(name: str, default: bool = False) -> bool:
    value = os.getenv(name)

    if value is None:
        return default

    return value.strip().lower() in {"1", "true", "yes", "on"}

def _env_int(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, str(default))))
    except (TypeError, ValueError):
        logger.warning("Invalid %s. Using %s.", name, default)
        return default

def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except (TypeError, ValueError):
        logger.warning("Invalid %s. Using %s.", name, default)
        return default

# Retry policy

def _should_retry(error: BaseException) -> bool:
    """Retry only transient LLM failures."""
    return isinstance(error, LLMGenerationError) and not error.no_retry

# Provider Interface

class LLMProvider(ABC):
    """
    Common interface for all LLM providers.
    """

    name: str

    model: str

    @abstractmethod
    def generate(
        self,
        prompt: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        images: Optional[List[str]] = None,
        json_mode: bool = False,
        timeout: Optional[float] = None,
    ) -> str:
        """Generate text from the provider."""

    @abstractmethod
    def health_check(self) -> bool:
        """Check provider availability."""

# OpenAI-compatible HTTP Provider

class OpenAICompatibleProvider(LLMProvider):
    """
    Base provider for OpenAI-compatible chat-completion APIs.
    """

    def __init__(
        self,
        *,
        base_url: str,
        model: str,
        api_key: str = "",
        timeout: float = 45.0,
        connect_timeout: float = 10.0,
        temperature: float = 0.7,
        max_tokens: int = 2048,
        client: Optional[Any] = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_url = f"{self.base_url}/chat/completions"

        self.model = model
        self.api_key = api_key

        self.timeout = timeout
        self.connect_timeout = connect_timeout

        self.default_temperature = temperature
        self.default_max_tokens = max_tokens

        self.client = client

    # Headers

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}

        if self.api_key:
            headers["Authorization"] = (f"Bearer {self.api_key}")

        return headers

    def _request_extras(self, *, json_mode: bool) -> Dict[str, Any]:
        """Provider-specific OpenAI-compatible request fields."""
        return {}

    # Prompt validation

    @staticmethod
    def _validate_prompt(prompt: str) -> str:
        if not isinstance(prompt, str):
            raise LLMGenerationError("Prompt must be a string.")

        prompt = prompt.strip()

        if not prompt:
            raise LLMGenerationError("Prompt cannot be empty.")

        return prompt

    # Message construction

    @staticmethod
    def _build_messages(
        prompt: str,
        system: Optional[str],
        images: Optional[List[str]],
    ) -> List[Dict[str, Any]]:
        messages: List[Dict[str, Any]] = []

        if system and system.strip():
            messages.append({"role": "system", "content": system.strip()})

        if images:
            content: List[Dict[str, Any]] = [{"type": "text", "text": prompt}]

            for image in images:
                if not isinstance(image, str):
                    continue

                if not image.strip():
                    continue

                content.append({"type": "image_url", "image_url": {"url": image}})

            messages.append({"role": "user", "content": content})

        else:
            messages.append({"role": "user", "content": prompt})

        return messages

    # Response extraction

    def _extract_text(self, payload: Any) -> str:
        if not isinstance(payload, dict):
            raise LLMGenerationError(f"{self.name} returned invalid response.")

        if payload.get("error"):
            error = payload["error"]

            if isinstance(error, dict):
                code = error.get("code", "unknown")

                message = str(error.get("message", "Unknown provider error."))

                raise LLMGenerationError(f"{self.name} API error " f"{code}: {message}")

            raise LLMGenerationError(f"{self.name} API error: {error}")

        try:
            choices = payload["choices"]

            choice = choices[0]

            message = choice["message"]

            content = message.get("content")

        except (KeyError, IndexError, TypeError) as error:
            raise LLMGenerationError(
                f"{self.name} returned an "
                "invalid response shape."
            ) from error

        # Normal string response
        if isinstance(content, str):
            text = content.strip()

        # Multimodal response
        elif isinstance(content, list):
            parts: List[str] = []

            for item in content:
                if not isinstance(item, dict):
                    continue

                text = item.get("text")

                if isinstance(text, str):
                    parts.append(text)

            text = "".join(parts).strip()

        else:
            text = ""

        if text:
            return text

        refusal = message.get("refusal")

        if refusal:
            raise LLMGenerationError(f"{self.name} refused the request: " f"{refusal}")

        finish_reason = choice.get("finish_reason")

        detail = ""

        if finish_reason:
            detail = (f" " f"(finish_reason={finish_reason})")

        raise LLMGenerationError(f"{self.name} returned no message content." f"{detail}")

    # HTTP request

    def _post(self, body: Dict[str, Any], *, timeout: Optional[float] = None) -> Any:
        timeout_value = (timeout if timeout is not None else self.timeout)

        # Injected HTTP client

        if self.client is not None:
            try:
                response = self.client.post(
                    self.api_url,
                    headers=self._headers(),
                    json=body,
                    timeout=timeout_value,
                )

                if hasattr(response, "raise_for_status"):
                    response.raise_for_status()

                if hasattr(response, "json"):
                    return response.json()

                return response

            except LLMGenerationError:
                raise

            except Exception as error:
                raise LLMGenerationError(f"{self.name} request failed: " f"{error}") from error

        # urllib fallback

        request = Request(
            self.api_url,
            data=json.dumps(body).encode("utf-8"),
            headers=self._headers(),
            method="POST",
        )

        try:
            with urlopen(request, timeout=timeout_value) as response:
                raw = response.read().decode("utf-8")

        except HTTPError as error:
            detail = self._http_error_detail(error)
            raise LLMGenerationError(f"{self.name} HTTP error {error.code}: {detail}") from error

        except (TimeoutError, socket.timeout) as error:
            raise LLMGenerationError(
                f"{self.name} request timed out "
                f"after {timeout_value:.0f}s.",
                timeout=True,
            ) from error

        except (URLError, OSError) as error:
            reason = getattr(error, "reason", error)

            raise LLMGenerationError(
                f"{self.name} connection failed: "
                f"{reason}",
                unavailable=True,
            ) from error

        try:
            return json.loads(raw)

        except json.JSONDecodeError as error:
            raise LLMGenerationError(f"{self.name} returned invalid JSON.") from error

    # HTTP error details

    def _http_error_detail(self, error: HTTPError) -> str:
        try:
            raw = error.read().decode("utf-8", errors="replace")[:500]

            payload = json.loads(raw)

            detail = payload.get("error", {})

            if isinstance(detail, dict):
                detail = detail.get("message", raw)

            detail = str(detail)

        except Exception:
            detail = str(error.reason)

        # Never expose API key
        if self.api_key:
            detail = detail.replace(self.api_key, "[REDACTED]")

        return detail

    # Generation

    @retry(
        retry=retry_if_exception(_should_retry),
        stop=stop_after_attempt(3),
        wait=wait_exponential(multiplier=1, min=1, max=8),
        reraise=True,
    )
    def generate(
        self,
        prompt: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        images: Optional[List[str]] = None,
        json_mode: bool = False,
        timeout: Optional[float] = None,
    ) -> str:
        prompt = self._validate_prompt(prompt)

        messages = self._build_messages(prompt, system, images)

        body: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": (self.default_temperature if temperature is None else temperature),
            "max_tokens": (self.default_max_tokens if max_tokens is None else max_tokens),
        }

        if json_mode:
            body["response_format"] = {"type": "json_object"}

        body.update(self._request_extras(json_mode=json_mode))

        try:
            payload = self._post(body, timeout=timeout)

            return self._extract_text(payload)

        except LLMGenerationError as error:
            self._mark_retry_policy(error)

            raise

    # Retry policy

    def _mark_retry_policy(self, error: LLMGenerationError) -> None:
        """
        Provider-specific retry policy.

        Local inference should not immediately repeat an expensive
        generation request.
        """

        return None

    # Health

    def health_check(self) -> bool:
        try:
            response = self.generate(
                "Reply with exactly one word: OK.",
                temperature=0,
                max_tokens=8,
            )

            return bool(response.strip())

        except LLMGenerationError:
            logger.warning("%s health check failed.", self.name, exc_info=True)

            return False

DEFAULT_QWEN_MODEL = "Qwen/Qwen3.5-0.8B"
_QWEN_LOCK = threading.Lock()
_QWEN_CACHE: Dict[str, tuple[Any, Any]] = {}


def _load_qwen_pipeline(model_name: str) -> tuple[Any, Any]:
    with _QWEN_LOCK:
        cached = _QWEN_CACHE.get(model_name)
        if cached is not None:
            return cached
        try:
            import torch
            from transformers import AutoModelForCausalLM, AutoTokenizer

            tokenizer = AutoTokenizer.from_pretrained(model_name)
            dtype = torch.float16 if torch.cuda.is_available() else torch.bfloat16
            model = AutoModelForCausalLM.from_pretrained(model_name, dtype=dtype, low_cpu_mem_usage=True)
            if torch.cuda.is_available():
                model = model.to("cuda")
            model.eval()
            _QWEN_CACHE[model_name] = (tokenizer, model)
            return tokenizer, model
        except Exception as error:
            raise LLMGenerationError(
                f"Failed to load local Qwen model '{model_name}': {error}",
                unavailable=True,
                no_retry=True,
            ) from error


class LocalLLMProvider(OpenAICompatibleProvider):
    """Pure-Python HuggingFace Qwen provider with optional OpenAI-compatible HTTP endpoint."""

    name = "Qwen"

    def __init__(
        self,
        *,
        base_url: str = "",
        model: str = DEFAULT_QWEN_MODEL,
        timeout: float = 45.0,
        connect_timeout: float = 10.0,
        temperature: float = 0.2,
        max_tokens: int = 1024,
        repeat_penalty: Optional[float] = 1.15,
        reasoning: str = "off",
        client: Optional[Any] = None,
    ) -> None:
        clean_url = (base_url or "").strip()
        super().__init__(
            base_url=clean_url,
            model=(model or DEFAULT_QWEN_MODEL).strip() or DEFAULT_QWEN_MODEL,
            timeout=timeout,
            connect_timeout=connect_timeout,
            temperature=temperature,
            max_tokens=max_tokens,
            client=client,
        )
        self.repeat_penalty = repeat_penalty
        self.reasoning = reasoning
        self.use_http = bool(clean_url) or client is not None

    def _assert_reachable(self) -> None:
        if not self.use_http or self.client is not None:
            return
        parsed = urlsplit(self.base_url)
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        try:
            with socket.create_connection((host, port), timeout=self.connect_timeout):
                return
        except OSError as error:
            raise LLMGenerationError(
                f"Qwen endpoint is not reachable at {host}:{port}.",
                unavailable=True,
                no_retry=True,
            ) from error

    def _generate_in_process(
        self,
        messages: List[Dict[str, Any]],
        *,
        temperature: Optional[float],
        max_tokens: Optional[int],
    ) -> str:
        import torch

        tokenizer, model = _load_qwen_pipeline(self.model)
        try:
            chat_kwargs: Dict[str, Any] = {"tokenize": False, "add_generation_prompt": True}
            if self.reasoning == "off":
                chat_kwargs["enable_thinking"] = False
            try:
                formatted = tokenizer.apply_chat_template(messages, **chat_kwargs)
            except TypeError:
                chat_kwargs.pop("enable_thinking", None)
                formatted = tokenizer.apply_chat_template(messages, **chat_kwargs)

            inputs = tokenizer([formatted], return_tensors="pt")
            device = next(model.parameters()).device
            inputs = {k: v.to(device) for k, v in inputs.items()}

            temp = self.default_temperature if temperature is None else float(temperature)
            limit = self.default_max_tokens if max_tokens is None else int(max_tokens)
            gen_kwargs: Dict[str, Any] = {
                "max_new_tokens": max(16, limit),
                "do_sample": temp > 0,
                "pad_token_id": tokenizer.pad_token_id or tokenizer.eos_token_id,
            }
            if temp > 0:
                gen_kwargs["temperature"] = temp

            with torch.no_grad():
                output_ids = model.generate(**inputs, **gen_kwargs)
            prompt_len = inputs["input_ids"].shape[1]
            generated = tokenizer.decode(output_ids[0][prompt_len:], skip_special_tokens=True).strip()
            if self.reasoning == "off":
                generated = re.sub(r"<think>.*?</think>\s*", "", generated, flags=re.DOTALL).strip()
            if not generated:
                raise LLMGenerationError("Local Qwen returned an empty response.", no_retry=True)
            return generated
        except LLMGenerationError:
            raise
        except Exception as error:
            raise LLMGenerationError(f"Local Qwen generation failed: {error}", no_retry=True) from error

    def generate(
        self,
        prompt: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        images: Optional[List[str]] = None,
        json_mode: bool = False,
        timeout: Optional[float] = None,
    ) -> str:
        if images:
            raise LLMGenerationError(
                "The configured local Qwen model does not support image input.",
                no_retry=True,
            )

        prompt = self._validate_prompt(prompt)
        messages = self._build_messages(prompt, system, None)

        if not self.use_http:
            return self._generate_in_process(messages, temperature=temperature, max_tokens=max_tokens)

        self._assert_reachable()
        body: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": self.default_temperature if temperature is None else temperature,
            "max_tokens": self.default_max_tokens if max_tokens is None else max_tokens,
        }
        if self.repeat_penalty is not None and self.repeat_penalty > 1.0:
            body["repeat_penalty"] = self.repeat_penalty
        if json_mode:
            body["response_format"] = {"type": "json_object"}
        if self.reasoning == "off":
            body["chat_template_kwargs"] = {"enable_thinking": False}

        try:
            payload = self._post(body, timeout=timeout)
            return self._extract_text(payload)
        except LLMGenerationError as error:
            error.no_retry = True
            raise

    def health_check(self) -> bool:
        if self.use_http:
            return super().health_check()
        return bool(self.model)

class AIGatewayProvider(LLMProvider):
    """Vercel AI Gateway chat-completions provider (zero local ML deps)."""

    name = "Vercel AI Gateway"

    def __init__(
        self,
        *,
        model: Optional[str] = None,
        timeout: float = 55.0,
        temperature: float = 0.2,
        max_tokens: int = 1024,
    ) -> None:
        from core.config import get_ai_gateway_model

        self.model = (model or get_ai_gateway_model()).strip() or get_ai_gateway_model()
        self.timeout = timeout
        self.default_temperature = temperature
        self.default_max_tokens = max_tokens

    def generate(
        self,
        prompt: str,
        *,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        images: Optional[List[str]] = None,
        json_mode: bool = False,
        timeout: Optional[float] = None,
    ) -> str:
        from core import ai_gateway

        clean_prompt = OpenAICompatibleProvider._validate_prompt(prompt)
        messages = OpenAICompatibleProvider._build_messages(clean_prompt, system, images)
        temp = self.default_temperature if temperature is None else temperature
        limit = self.default_max_tokens if max_tokens is None else max_tokens
        req_timeout = self.timeout if timeout is None else timeout
        try:
            return ai_gateway.chat_completion(
                messages,
                model=self.model,
                temperature=temp,
                max_tokens=limit,
                json_mode=json_mode,
                timeout=req_timeout,
            )
        except ai_gateway.AIGatewayError as error:
            raise LLMGenerationError(
                str(error),
                unavailable=error.unavailable,
                timeout=error.timeout,
                no_retry=error.no_retry,
            ) from error

    def health_check(self) -> bool:
        try:
            response = self.generate("Reply with exactly one word: OK.", temperature=0, max_tokens=8)
            return bool(response.strip())
        except LLMGenerationError:
            logger.warning("%s health check failed.", self.name, exc_info=True)
            return False


class LLMService:
    """Application-facing Qwen / Vercel AI Gateway LLM service."""

    def __init__(
        self,
        client: Optional[Any] = None,
        provider_override: Optional[str] = None,
    ) -> None:
        from core.ai_gateway import is_ai_gateway_enabled

        if isinstance(provider_override, str) and provider_override.strip():
            configured = provider_override.strip().lower()
        else:
            raw_env = os.getenv("LLM_PROVIDER", "").strip().lower()
            configured = raw_env if raw_env else ("gateway" if is_ai_gateway_enabled() else "qwen")

        from core.config import IS_VERCEL

        self.connect_timeout = _env_float("LLM_CONNECT_TIMEOUT", 10.0)
        self.request_timeout = _env_float("LLM_REQUEST_TIMEOUT", _env_float("LOCAL_LLM_TIMEOUT", 45.0))
        default_notes_timeout = 45.0 if IS_VERCEL else max(self.request_timeout, 240.0)
        self.notes_timeout = _env_float("NOTES_LLM_TIMEOUT", default_notes_timeout)

        if configured in {"gateway", "ai-gateway", "vercel", "gemini"}:
            self.provider_key = "gateway"
            self.local_enabled = False
            self.provider: LLMProvider = AIGatewayProvider(
                model=os.getenv("AI_GATEWAY_MODEL", "").strip() or None,
                timeout=max(self.request_timeout, 55.0),
                temperature=_env_float("AI_GATEWAY_TEMPERATURE", _env_float("LOCAL_LLM_TEMPERATURE", 0.2)),
                max_tokens=_env_int("AI_GATEWAY_MAX_TOKENS", _env_int("LOCAL_LLM_MAX_TOKENS", 1024)),
            )
            logger.info("LLM configured: provider=%s model=%s", self.provider.name, self.provider.model)
            return

        if configured not in {"qwen", "local"}:
            raise LLMConfigurationError("Only Qwen ('qwen' / 'local') or Vercel AI Gateway ('gateway') is supported.")

        self.provider_key = "qwen"
        self.local_enabled = True
        self.provider = LocalLLMProvider(
            base_url=os.getenv("LOCAL_LLM_BASE_URL", ""),
            model=os.getenv("LOCAL_LLM_MODEL", DEFAULT_QWEN_MODEL),
            timeout=self.request_timeout,
            connect_timeout=self.connect_timeout,
            temperature=_env_float("LOCAL_LLM_TEMPERATURE", 0.2),
            max_tokens=_env_int("LOCAL_LLM_MAX_TOKENS", 1024),
            repeat_penalty=_env_float("LOCAL_LLM_REPEAT_PENALTY", 1.15),
            reasoning=os.getenv("LOCAL_LLM_REASONING", "off").strip().lower(),
            client=client,
        )

        logger.info("LLM configured: provider=%s model=%s", self.provider.name, self.provider.model)

    # Provider information

    @property
    def provider_name(self) -> str:
        return self.provider.name

    @property
    def model_name(self) -> str:
        return self.provider.model

    def active_provider_info(self) -> Dict[str, str]:
        return {"llm_provider": self.provider_key, "llm_model": self.provider.model}

    # Generate

    def generate(
        self,
        prompt: str,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        system: Optional[str] = None,
        images: Optional[List[str]] = None,
        timeout: Optional[float] = None,
    ) -> str:
        started = time.perf_counter()
        result = self.provider.generate(
            prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            system=system,
            images=images,
            timeout=timeout,
        )
        self._log_perf("answer", prompt, result, started)
        return result

    # JSON generation

    def generate_json(
        self,
        prompt: str,
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        images: Optional[List[str]] = None,
        timeout: Optional[float] = None,
    ) -> str:
        started = time.perf_counter()
        result = self.provider.generate(
            prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            images=images,
            json_mode=True,
            timeout=timeout,
        )
        self._log_perf("generate_json", prompt, result, started)
        return result

    @staticmethod
    def _log_perf(call: str, prompt: str, result: str, started: float) -> None:
        """Emit lightweight, PII-safe LLM timing diagnostics to stderr."""
        elapsed = max(time.perf_counter() - started, 1e-9)
        input_tokens = len(str(prompt or "").split())
        output_tokens = len(str(result or "").split())
        logging.getLogger("StudyGenie.AI").info(
            "[LLM-PERF] Call: %s Input tokens: %d Output tokens: %d Total tokens: %d Time: %.2fs Tokens/sec: %.2f",
            call, input_tokens, output_tokens, input_tokens + output_tokens, elapsed, output_tokens / elapsed,
        )

    # Notes generation

    def generate_notes(
        self,
        prompt: str,
        *,
        max_tokens: Optional[int] = None,
        temperature: Optional[float] = None,
    ) -> str:
        return self.generate(
            prompt,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout=self.notes_timeout,
        )

    # Health check

    def health_check(self) -> bool:
        return self.provider.health_check()

# Shared Service

try:
    llm_service: Optional[LLMService] = LLMService()
except LLMConfigurationError:
    llm_service = None

__all__ = [
    "AIGatewayProvider",
    "LLMConfigurationError",
    "LLMGenerationError",
    "LLMProvider",
    "LocalLLMProvider",
    "LLMService",
    "llm_service",
]
