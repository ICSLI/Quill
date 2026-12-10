"""Synchronous client for OpenAI-compatible Chat Completions endpoints."""

import json
import logging
import math
import threading
from typing import List, Dict, Any, Optional
from urllib.parse import urlsplit

import httpx

logger = logging.getLogger(__name__)
RESERVED_PARAMS = frozenset({"model", "messages", "stream"})
DEFAULT_TIMEOUT = 30.0
MIN_TIMEOUT = 5.0
MAX_TIMEOUT = 300.0
CONNECT_TIMEOUT = 10.0
WRITE_TIMEOUT = 10.0
POOL_TIMEOUT = 5.0
MAX_RESPONSE_BYTES = 5 * 1024 * 1024


class APIProviderError(RuntimeError):
    """An API failure with a locally written message safe to show to users."""

    def __init__(self, message: str, *, status_code: int = 0, timed_out: bool = False, cancelled: bool = False):
        super().__init__(message)
        self.status_code = status_code
        self.timed_out = timed_out
        self.cancelled = cancelled


class RequestCancelledError(APIProviderError):
    """Raised when an in-flight API request is cancelled by the user."""

    def __init__(self, message: str = "Request cancelled."):
        super().__init__(message, cancelled=True)


def validate_timeout(timeout: Any) -> float:
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise ValueError(f"Timeout must be a number between {int(MIN_TIMEOUT)} and {int(MAX_TIMEOUT)} seconds.")
    value = float(timeout)
    if not math.isfinite(value) or not MIN_TIMEOUT <= value <= MAX_TIMEOUT:
        raise ValueError(f"Timeout must be between {int(MIN_TIMEOUT)} and {int(MAX_TIMEOUT)} seconds.")
    return value


def validate_api_key(api_key: str) -> None:
    if api_key and (not api_key.isascii() or not api_key.isprintable() or " " in api_key):
        raise ValueError("The API key contains a space, line break, or hidden character. Paste it again.")


def validate_api_url(base_url: str) -> str:
    """Return a normalized HTTP(S) base URL or raise a useful input error."""
    if not isinstance(base_url, str):
        raise ValueError("Base URL must be a string")
    value = base_url.strip().rstrip("/")
    try:
        parsed = urlsplit(value)
        valid = parsed.scheme in {"http", "https"} and bool(parsed.hostname)
        # Accessing port also validates malformed/out-of-range ports.
        parsed.port
    except ValueError as exc:
        raise ValueError("Base URL has an invalid host or port") from exc
    if (not valid or any(character.isspace() for character in value)
            or parsed.username is not None or parsed.password is not None
            or parsed.query or parsed.fragment or "?" in value or "#" in value):
        raise ValueError("Base URL must be an HTTP(S) URL without credentials, query, or fragment")
    return value


def _build_timeout(read_timeout: float) -> httpx.Timeout:
    return httpx.Timeout(
        connect=min(CONNECT_TIMEOUT, read_timeout),
        read=read_timeout,
        write=min(WRITE_TIMEOUT, read_timeout),
        pool=min(POOL_TIMEOUT, read_timeout),
    )


class OAICompatibleProvider:
    """Reuse one HTTP connection pool for a configured API endpoint."""

    def __init__(self):
        self.base_url: Optional[str] = None
        self.api_key: Optional[str] = None
        self.model: str = "gpt-4"
        self.client: Optional[httpx.Client] = None
        self.timeout: float = DEFAULT_TIMEOUT
        self._lock = threading.Lock()
        self._configured = False
        self._cancel_event: Optional[threading.Event] = None
        self._active_response: Optional[httpx.Response] = None

    def _create_client(self, base_url: str, api_key: str, read_timeout: float) -> httpx.Client:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        return httpx.Client(base_url=base_url, headers=headers, timeout=_build_timeout(read_timeout))

    def configure(self, base_url: str, api_key: str, model: str, timeout: Optional[float] = None) -> None:
        base_url = validate_api_url(base_url)
        validate_api_key(api_key)
        if not isinstance(model, str) or not model.strip():
            raise ValueError("Model cannot be empty")
        model = model.strip()
        read_timeout = validate_timeout(self.timeout if timeout is None else timeout)
        desired_timeout = _build_timeout(read_timeout)

        if (self.client is not None and not self.client.is_closed
                and self.base_url == base_url and self.api_key == api_key
                and self.client.timeout == desired_timeout):
            self.model = model
            self.timeout = read_timeout
            self._configured = True
            return

        # Construct first so invalid new settings do not destroy a working client.
        client = self._create_client(base_url, api_key, read_timeout)
        self.close()
        self.base_url, self.api_key, self.model = base_url, api_key, model
        self.timeout = read_timeout
        self.client = client
        self._configured = True
        logger.info("Configured API endpoint, model: %s, timeout: %ss", self.model, read_timeout)

    def is_configured(self) -> bool:
        return (self.client is not None and not self.client.is_closed) or self._configured

    def cancel_active(self) -> bool:
        """Immediately abort an in-flight request by closing its active transport."""
        with self._lock:
            cancel_event = self._cancel_event
            if cancel_event is None:
                return False
            cancel_event.set()
            response = self._active_response
            client = self.client
            self.client = None
        if response is not None:
            try:
                response.close()
            except Exception:
                pass
        if client is not None:
            try:
                client.close()
            except Exception:
                pass
        return True

    def _ensure_client(self) -> httpx.Client:
        with self._lock:
            if self.client is not None and not self.client.is_closed:
                return self.client
            if not self._configured or not self.base_url:
                raise ValueError("API provider not configured. Call configure() first.")
            self.client = self._create_client(self.base_url, self.api_key or "", self.timeout)
            return self.client

    def complete(
        self,
        messages: List[Dict[str, str]],
        temperature: Optional[float] = 0.7,
        max_tokens: Optional[int] = None,
        additional_params: Optional[Dict[str, Any]] = None,
    ) -> str:
        if not self.is_configured():
            raise ValueError("API provider not configured. Call configure() first.")
        if additional_params is not None and not isinstance(additional_params, dict):
            raise ValueError("Additional parameters must be a JSON object")
        if additional_params and RESERVED_PARAMS.intersection(additional_params):
            raise ValueError("Additional parameters cannot override model, messages, or stream")
        payload: Dict[str, Any] = {
            "model": self.model, "messages": messages, "stream": False,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if max_tokens is not None:
            payload["max_tokens"] = max_tokens
        if additional_params:
            payload.update(additional_params)
        if "temperature" in payload and payload["temperature"] is None:
            del payload["temperature"]

        client = self._ensure_client()
        cancel_event = threading.Event()
        with self._lock:
            self._cancel_event = cancel_event
            self._active_response = None

        try:
            with client.stream("POST", "chat/completions", json=payload) as response:
                with self._lock:
                    self._active_response = response
                if cancel_event.is_set():
                    raise RequestCancelledError()
                response.raise_for_status()
                chunks = []
                total_bytes = 0
                for chunk in response.iter_bytes():
                    if cancel_event.is_set():
                        raise RequestCancelledError()
                    total_bytes += len(chunk)
                    if total_bytes > MAX_RESPONSE_BYTES:
                        raise APIProviderError("API response was too large to process; original text was preserved")
                    chunks.append(chunk)
                if cancel_event.is_set():
                    raise RequestCancelledError()
                raw_body = b"".join(chunks)

            data = json.loads(raw_body)
            choices = data.get("choices") if isinstance(data, dict) else None
            if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
                raise APIProviderError("Invalid API response: no completion choices")
            choice = choices[0]
            # Never replace a selection with a truncated/refused answer.
            finish_reason = choice.get("finish_reason")
            if finish_reason is not None and not isinstance(finish_reason, str):
                raise APIProviderError("Invalid API response: completion status must be a string or null")
            if finish_reason in {"length", "content_filter"}:
                raise APIProviderError("API response was truncated or filtered; original text was preserved")
            message = choice.get("message")
            if finish_reason in {"tool_calls", "function_call"} or (
                isinstance(message, dict) and (message.get("tool_calls") or message.get("function_call"))
            ):
                raise APIProviderError("API response requested a tool instead of text; original text was preserved")
            if finish_reason in {"refusal", "refused"} or (isinstance(message, dict) and message.get("refusal")):
                raise APIProviderError("The API refused the request; original text was preserved")
            content = message.get("content") if isinstance(message, dict) else None
            if not isinstance(content, str) or not content.strip():
                raise APIProviderError("API response contains no usable text; original text was preserved")
            logger.info("API call successful, response length: %s", len(content))
            return content
        except RequestCancelledError:
            raise
        except APIProviderError:
            if cancel_event.is_set():
                raise RequestCancelledError() from None
            raise
        except httpx.HTTPStatusError as exc:
            if cancel_event.is_set():
                raise RequestCancelledError() from None
            # Error responses can echo the selected text, so do not log the body.
            status = exc.response.status_code
            logger.warning("API HTTP error: %s", status)
            detail = self._http_error_message(status)
            # The response body and even the reason phrase can echo private input.
            # Suppress the original exception chain so traceback logging stays safe.
            raise APIProviderError(f"API error ({status}): {detail}", status_code=status) from None
        except httpx.TimeoutException:
            if cancel_event.is_set():
                raise RequestCancelledError() from None
            raise APIProviderError(
                f"API request timed out after {int(self.timeout)}s. Try again or adjust Timeout in Settings.",
                timed_out=True,
            ) from None
        except httpx.RequestError as exc:
            if cancel_event.is_set():
                raise RequestCancelledError() from None
            raise APIProviderError(
                f"API connection failed ({type(exc).__name__}). Check the endpoint and network."
            ) from None
        except (ValueError, TypeError, KeyError):
            if cancel_event.is_set():
                raise RequestCancelledError() from None
            raise APIProviderError("Invalid API response: expected a JSON text completion") from None
        except Exception:
            if cancel_event.is_set():
                raise RequestCancelledError() from None
            raise
        finally:
            with self._lock:
                if self._cancel_event is cancel_event:
                    self._active_response = None
                    self._cancel_event = None

    def close(self) -> None:
        with self._lock:
            self._configured = False
            client, self.client = self.client, None
        if client is not None:
            client.close()

    @staticmethod
    def _http_error_message(status_code: int) -> str:
        messages = {
            400: "Request rejected. Check the model and Additional Params.",
            401: "Authentication failed. Check the saved API key.",
            403: "Access denied. Check the API key and model permissions.",
            404: "Endpoint or model not found. Check the Base URL and model.",
            408: "The provider timed out. Try again.",
            413: "Request too large. Select less text and try again.",
            422: "Request parameters rejected. Check the model and Additional Params.",
            429: "Rate limit or quota reached. Check your usage or try again later.",
        }
        if status_code >= 500:
            return "The provider is unavailable. Try again later."
        return messages.get(status_code, "Request failed. Check the endpoint and provider configuration.")

    def __del__(self):
        try:
            self.close()
        except Exception:
            pass
