"""Unified LLM Gateway and provider abstraction for AgentFrontier.

Supports ``mock`` (default, zero-dependency, context-grounded), ``gemini``, ``claude``, and ``openai`` providers.
All LLM calls from agents go through :class:`LLMGateway` so settings, telemetry, secret resolution, and runtime
reconfiguration are handled uniformly by AgentFrontier.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Protocol, runtime_checkable

from ..cache import CacheScope, MemoryCacheStore, SemanticCache, normalise_intent
from ..errors import AgentFrontierError

DEFAULT_MODELS: dict[str, str] = {
    "mock": "mock-frontier-v1",
    "foundry": "grok-4.7",
    "gemini": "gemini-2.5-flash",
    "claude": "claude-sonnet-4-20250514",
    "openai": "gpt-4o-mini",
}


@dataclass
class LLMConfig:
    """Configuration for an LLM backend."""

    provider: str = "mock"
    model: str | None = None
    api_key: str | None = None
    temperature: float = 0.2
    max_tokens: int = 1500
    base_url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def resolved_model(self) -> str:
        p = (self.provider or "mock").lower()
        return self.model or DEFAULT_MODELS.get(p, "mock-frontier-v1")

    def to_safe_dict(self) -> dict[str, Any]:
        """Serialize without exposing raw API keys."""
        return {
            "provider": self.provider,
            "model": self.resolved_model(),
            "has_api_key": bool(self.api_key),
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "base_url": self.base_url,
        }


@dataclass
class LLMMessage:
    role: str  # "system" | "user" | "assistant" | "tool"
    content: str
    name: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class LLMResponse:
    content: str
    provider: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    latency_ms: int = 0
    raw: Any = None
    cache_hit: bool = False
    diagnostics: dict[str, Any] = field(default_factory=dict)


@runtime_checkable
class LLMProvider(Protocol):
    id: str

    def generate(self, messages: list[LLMMessage], config: LLMConfig) -> LLMResponse: ...


class MockLLMProvider:
    """Context-grounded Mock LLM for local simulation, testing, and zero-cost demos.

    If a custom ``responder`` callable is supplied, it is invoked with ``(messages, config)``.
    Otherwise, it synthesizes a grounded answer from the latest user message and any injected
    AgentFrontier data context.
    """

    id = "mock"

    def __init__(self, responder: Callable[[list[LLMMessage], LLMConfig], str] | None = None):
        self._responder = responder

    def generate(self, messages: list[LLMMessage], config: LLMConfig) -> LLMResponse:
        t0 = time.perf_counter()
        if self._responder is not None:
            text = self._responder(messages, config)
        else:
            user_msgs = [m.content for m in messages if m.role == "user"]
            sys_msgs = [m.content for m in messages if m.role == "system"]
            question = user_msgs[-1] if user_msgs else ""
            context_snippet = ""
            for m in reversed(messages):
                if m.metadata.get("is_context") or "CONTEXT:" in m.content:
                    context_snippet = m.content[:1200]
                    break
            if context_snippet:
                text = (
                    f"[MockLLM | {config.resolved_model()}] Grounded response for: {question}\n\n"
                    f"Based on live AgentFrontier data context:\n{context_snippet}"
                )
            else:
                role_hint = sys_msgs[0][:120] if sys_msgs else "AgentFrontier Assistant"
                text = f"[MockLLM | {config.resolved_model()}] ({role_hint}) Received: {question}"
        elapsed = int((time.perf_counter() - t0) * 1000)
        prompt_tokens = sum(max(1, len(m.content) // 4) for m in messages)
        completion_tokens = max(1, len(text) // 4)
        return LLMResponse(
            content=text,
            provider="mock",
            model=config.resolved_model(),
            usage={"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens},
            latency_ms=elapsed,
        )


def _require_key(config: LLMConfig, env_var: str) -> str:
    key = (config.api_key or os.environ.get(env_var) or "").strip()
    if not key:
        raise AgentFrontierError(
            AgentFrontierError.AUTH_FAILED,
            f"API key required for LLM provider '{config.provider}'. "
            f"Set it in agent settings or {env_var}.",
        )
    return key


class OpenAILLMProvider:
    """OpenAI Chat Completions provider (uses ``openai`` SDK if installed, else HTTPS)."""

    id = "openai"

    def generate(self, messages: list[LLMMessage], config: LLMConfig) -> LLMResponse:
        key = _require_key(config, "OPENAI_API_KEY")
        model = config.resolved_model()
        t0 = time.perf_counter()
        payload_msgs = [{"role": m.role if m.role != "tool" else "user", "content": m.content} for m in messages]
        try:
            import openai  # type: ignore[import-not-found]

            client = openai.OpenAI(api_key=key, base_url=config.base_url) if config.base_url else openai.OpenAI(api_key=key)
            resp = client.chat.completions.create(
                model=model,
                messages=payload_msgs,
                temperature=config.temperature,
                max_tokens=config.max_tokens,
            )
            content = resp.choices[0].message.content or ""
            usage = {
                "prompt_tokens": getattr(resp.usage, "prompt_tokens", 0) or 0,
                "completion_tokens": getattr(resp.usage, "completion_tokens", 0) or 0,
            }
            return LLMResponse(
                content=content,
                provider="openai",
                model=model,
                usage=usage,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                raw=resp,
            )
        except ImportError:
            url = (config.base_url or "https://api.openai.com/v1").rstrip("/") + "/chat/completions"
            data = _http_json(
                url,
                {"model": model, "messages": payload_msgs, "temperature": config.temperature, "max_tokens": config.max_tokens},
                headers={"Authorization": f"Bearer {key}"},
            )
            content = data["choices"][0]["message"]["content"]
            return LLMResponse(
                content=content,
                provider="openai",
                model=model,
                usage=data.get("usage", {}),
                latency_ms=int((time.perf_counter() - t0) * 1000),
                raw=data,
            )


class FoundryLLMProvider:
    """Microsoft Foundry deployed-model provider (OpenAI v1 compatible endpoint on Foundry)."""

    id = "foundry"

    def generate(self, messages: list[LLMMessage], config: LLMConfig) -> LLMResponse:
        key = _require_key(config, "AZURE_FOUNDRY_API_KEY")
        raw_base = (config.base_url or config.extra.get("endpoint") or os.environ.get("AZURE_FOUNDRY_ENDPOINT") or "").strip()
        if not raw_base:
            raise AgentFrontierError.invalid_config(
                "Microsoft Foundry LLM provider requires base_url (or endpoint / AZURE_FOUNDRY_ENDPOINT)."
            )
        from urllib.parse import urlparse

        parsed = urlparse(raw_base)
        base_url = raw_base.rstrip("/") + "/" if "/openai/" in raw_base else f"{parsed.scheme}://{parsed.netloc}/openai/v1/"
        delegated_cfg = LLMConfig(
            provider="openai",
            model=config.resolved_model(),
            api_key=key,
            temperature=config.temperature,
            max_tokens=config.max_tokens,
            base_url=base_url,
            extra=config.extra,
        )
        resp = OpenAILLMProvider().generate(messages, delegated_cfg)
        return LLMResponse(
            content=resp.content,
            provider="foundry",
            model=resp.model,
            usage=resp.usage,
            latency_ms=resp.latency_ms,
            raw=resp.raw,
        )


class ClaudeLLMProvider:
    """Anthropic Claude Messages provider (uses ``anthropic`` SDK if installed, else HTTPS)."""

    id = "claude"

    def generate(self, messages: list[LLMMessage], config: LLMConfig) -> LLMResponse:
        key = _require_key(config, "ANTHROPIC_API_KEY")
        model = config.resolved_model()
        t0 = time.perf_counter()
        system_parts = [m.content for m in messages if m.role == "system"]
        chat_msgs = [
            {"role": "assistant" if m.role == "assistant" else "user", "content": m.content}
            for m in messages
            if m.role != "system"
        ]
        if not chat_msgs:
            chat_msgs = [{"role": "user", "content": "Hello"}]
        system_text = "\n\n".join(system_parts)

        try:
            import anthropic  # type: ignore[import-not-found]

            client = anthropic.Anthropic(api_key=key)
            kwargs: dict[str, Any] = {
                "model": model,
                "max_tokens": config.max_tokens,
                "temperature": config.temperature,
                "messages": chat_msgs,
            }
            if system_text:
                kwargs["system"] = system_text
            resp = client.messages.create(**kwargs)
            content = "".join(b.text for b in resp.content if getattr(b, "type", "") == "text")
            usage = {
                "prompt_tokens": getattr(resp.usage, "input_tokens", 0) or 0,
                "completion_tokens": getattr(resp.usage, "output_tokens", 0) or 0,
            }
            return LLMResponse(
                content=content,
                provider="claude",
                model=model,
                usage=usage,
                latency_ms=int((time.perf_counter() - t0) * 1000),
                raw=resp,
            )
        except ImportError:
            body: dict[str, Any] = {
                "model": model,
                "max_tokens": config.max_tokens,
                "temperature": config.temperature,
                "messages": chat_msgs,
            }
            if system_text:
                body["system"] = system_text
            data = _http_json(
                "https://api.anthropic.com/v1/messages",
                body,
                headers={"x-api-key": key, "anthropic-version": "2023-06-01"},
            )
            content = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
            return LLMResponse(
                content=content,
                provider="claude",
                model=model,
                usage=data.get("usage", {}),
                latency_ms=int((time.perf_counter() - t0) * 1000),
                raw=data,
            )


class GeminiLLMProvider:
    """Google Gemini provider (uses ``google-genai`` SDK if installed, else HTTPS)."""

    id = "gemini"

    def generate(self, messages: list[LLMMessage], config: LLMConfig) -> LLMResponse:
        key = _require_key(config, "GEMINI_API_KEY")
        model = config.resolved_model()
        t0 = time.perf_counter()
        system_parts = [m.content for m in messages if m.role == "system"]
        prompt_parts = [f"{m.role.upper()}: {m.content}" for m in messages if m.role != "system"]
        full_prompt = "\n\n".join(prompt_parts)
        if system_parts:
            full_prompt = f"SYSTEM INSTRUCTIONS:\n{chr(10).join(system_parts)}\n\n{full_prompt}"

        try:
            from google import genai  # type: ignore[import-not-found]

            client = genai.Client(api_key=key)
            resp = client.models.generate_content(model=model, contents=full_prompt)
            content = getattr(resp, "text", "") or ""
            return LLMResponse(
                content=content,
                provider="gemini",
                model=model,
                usage={},
                latency_ms=int((time.perf_counter() - t0) * 1000),
                raw=resp,
            )
        except ImportError:
            url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent?key={key}"
            data = _http_json(
                url,
                {
                    "contents": [{"parts": [{"text": full_prompt}]}],
                    "generationConfig": {"temperature": config.temperature, "maxOutputTokens": config.max_tokens},
                },
                headers={},
            )
            candidates = data.get("candidates", [])
            parts = candidates[0].get("content", {}).get("parts", []) if candidates else []
            content = "".join(p.get("text", "") for p in parts)
            return LLMResponse(
                content=content,
                provider="gemini",
                model=model,
                usage=data.get("usageMetadata", {}),
                latency_ms=int((time.perf_counter() - t0) * 1000),
                raw=data,
            )


def _http_json(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json", **headers},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:300]
        raise AgentFrontierError.query(f"LLM HTTP {e.code}: {detail}", e) from e
    except Exception as e:  # noqa: BLE001
        raise AgentFrontierError.connection(f"LLM request failed: {e}", e) from e


class LLMGateway:
    """Central AgentFrontier LLM Gateway managing provider registration, SemanticCache, and call diagnostics."""

    def __init__(
        self,
        config: LLMConfig | None = None,
        mock_responder: Callable[[list[LLMMessage], LLMConfig], str] | None = None,
        semantic_cache: SemanticCache | None = None,
    ):
        self.config = config or LLMConfig()
        self._providers: dict[str, LLMProvider] = {
            "mock": MockLLMProvider(responder=mock_responder),
            "foundry": FoundryLLMProvider(),
            "openai": OpenAILLMProvider(),
            "claude": ClaudeLLMProvider(),
            "gemini": GeminiLLMProvider(),
        }
        self.semantic_cache: SemanticCache = semantic_cache or SemanticCache(MemoryCacheStore())
        self.call_count = 0
        self.cache_hits = 0
        self.tokens_saved = 0
        self.last_response: LLMResponse | None = None

    def register_provider(self, provider: LLMProvider) -> None:
        self._providers[provider.id.lower()] = provider

    def set_mock_responder(self, responder: Callable[[list[LLMMessage], LLMConfig], str] | None) -> None:
        self._providers["mock"] = MockLLMProvider(responder=responder)

    def reconfigure(self, config: LLMConfig) -> None:
        self.config = config

    def complete(
        self,
        messages: list[LLMMessage],
        config: LLMConfig | None = None,
        *,
        cache_scope: CacheScope | None = None,
        use_cache: bool = True,
    ) -> LLMResponse:
        t0 = time.perf_counter()
        cfg = config or self.config
        pid = (cfg.provider or "mock").lower()
        provider = self._providers.get(pid)
        if provider is None:
            raise AgentFrontierError.unsupported(f"Unknown LLM provider: {cfg.provider!r}")

        user_prompt = next((m.content for m in reversed(messages) if m.role == "user"), "")
        ctx_digest = next((m.content for m in messages if m.metadata.get("is_context")), "")
        scope = cache_scope or CacheScope(purpose="llm_complete", model_version=f"{pid}:{cfg.resolved_model()}")
        norm_req = {"prompt": normalise_intent(user_prompt), "context": ctx_digest[:400]}

        if use_cache and user_prompt:
            hit = self.semantic_cache.get("result", scope, norm_req)
            if hit is not None and isinstance(hit.value, dict):
                saved = int(hit.value.get("total_tokens", 0) or 0)
                self.cache_hits += 1
                self.tokens_saved += saved
                elapsed = int((time.perf_counter() - t0) * 1000)
                resp = LLMResponse(
                    content=hit.value["content"],
                    provider=pid,
                    model=cfg.resolved_model(),
                    usage={"prompt_tokens": 0, "completion_tokens": 0, "tokens_saved": saved},
                    latency_ms=elapsed,
                    cache_hit=True,
                    diagnostics={
                        "execution_path": "semantic_cache_hit",
                        "llm_used": False,
                        "cache_hit": True,
                        "cache_key": hit.key,
                        "tokens_saved": saved,
                        "provider": pid,
                        "model": cfg.resolved_model(),
                        "elapsed_ms": elapsed,
                    },
                )
                self.last_response = resp
                return resp

        resp = provider.generate(messages, cfg)
        self.call_count += 1
        p_tok = int(resp.usage.get("prompt_tokens", resp.usage.get("input_tokens", 0)) or 0)
        c_tok = int(resp.usage.get("completion_tokens", resp.usage.get("output_tokens", 0)) or 0)
        total_tok = p_tok + c_tok or max(1, (sum(len(m.content) for m in messages) + len(resp.content)) // 4)
        resp.diagnostics = {
            "execution_path": "llm_api",
            "llm_used": True,
            "cache_hit": False,
            "provider": resp.provider,
            "model": resp.model,
            "token_usage": {"prompt_tokens": p_tok, "completion_tokens": c_tok, "total_tokens": total_tok},
            "elapsed_ms": resp.latency_ms,
        }
        if use_cache and user_prompt:
            self.semantic_cache.put(
                "result",
                scope,
                norm_req,
                {"content": resp.content, "total_tokens": total_tok},
                ttl_s=300,
            )
        self.last_response = resp
        return resp
