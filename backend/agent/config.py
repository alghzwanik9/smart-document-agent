"""The local model the agent talks to. It reuses the backend's LLM_* settings (one place to point at Ollama), refuses a
model that is not on this machine or its private network, and switches the SDK's tracing off: nothing leaves the host."""
from __future__ import annotations

import ipaddress
import os
from dataclasses import dataclass, field
from urllib.parse import urlparse

os.environ.setdefault("OPENAI_AGENTS_DISABLE_TRACING", "1")      # before the SDK is imported, as well as the call below

from agents import OpenAIChatCompletionsModel, set_tracing_disabled  # noqa: E402
from openai import AsyncOpenAI  # noqa: E402

from core.config import Settings, load_settings  # noqa: E402

DEFAULT_BASE_URL = "http://localhost:11434/v1"
DEFAULT_MODEL = "qwen2.5:7b"
DEFAULT_API_KEY = "ollama"          # Ollama ignores it; the OpenAI client only needs a value

set_tracing_disabled(True)


class RemoteModelRefused(ValueError):
    """LLM_BASE_URL points outside this machine and its private network: payroll rows would leave it."""


@dataclass(frozen=True)
class LocalModelConfig:
    base_url: str
    model: str
    api_key: str = field(repr=False)
    timeout_seconds: float


def is_local_url(url: str) -> bool:
    """True for loopback and private addresses, and for single-label names (`localhost`, the compose service `ollama`)."""
    host = (urlparse(url).hostname or "").strip("[]").lower()
    if not host:
        return False
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return "." not in host
    return address.is_loopback or address.is_private


def local_model_config(settings: Settings | None = None) -> LocalModelConfig:
    settings = settings or load_settings()
    config = LocalModelConfig(
        base_url=settings.llm_base_url or DEFAULT_BASE_URL,
        model=settings.llm_model or DEFAULT_MODEL,
        api_key=settings.llm_api_key or DEFAULT_API_KEY,
        timeout_seconds=settings.llm_timeout_seconds,
    )
    if not is_local_url(config.base_url):
        raise RemoteModelRefused("The local agent only talks to a model on this machine or its private network: "
                                 "point LLM_BASE_URL at Ollama (e.g. http://localhost:11434/v1)")
    return config


def build_local_model(config: LocalModelConfig | None = None) -> OpenAIChatCompletionsModel:
    """An OpenAI-compatible chat-completions model behind Ollama."""
    config = config or local_model_config()
    client = AsyncOpenAI(base_url=config.base_url, api_key=config.api_key, timeout=config.timeout_seconds,
                         max_retries=0)
    return OpenAIChatCompletionsModel(model=config.model, openai_client=client)
