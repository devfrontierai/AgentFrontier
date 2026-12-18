"""AgentFactory and platform adapters for AgentFrontier.

Keeps domain agents (``aiagents``) completely abstracted from underlying agent SDKs
(Microsoft Foundry / Agent Framework, LangChain/LangGraph, Google Agent SDK, AWS Agent SDK).
"""

from __future__ import annotations

import json
import time
import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Callable

from ..cache import CacheScope, MemoryCacheStore, SemanticCache
from ..errors import AgentFrontierError
from ..model import ConnectionConfig
from .llm import LLMConfig, LLMGateway, LLMMessage, LLMResponse
from .memory import FoundryCacheStore, FoundryMemoryManager, FoundryRunRecord
from .tools import AgentTool, DataSourceToolkit


class AgentPlatform:
    MICROSOFT_FOUNDRY = "microsoft_foundry"
    LANGGRAPH = "langgraph"
    GOOGLE_ADK = "google_adk"
    GOOGLE_CLOUD = "google_cloud"
    AWS_AGENT_SDK = "aws_agent_sdk"
    AWS_BEDROCK = "aws_bedrock"

    @staticmethod
    def normalize(platform: str | None) -> str:
        raw = (platform or AgentPlatform.MICROSOFT_FOUNDRY).strip().lower()
        aliases = {
            "foundry": AgentPlatform.MICROSOFT_FOUNDRY,
            "azure_foundry": AgentPlatform.MICROSOFT_FOUNDRY,
            "microsoft_foundry": AgentPlatform.MICROSOFT_FOUNDRY,
            "aws_bedrock": AgentPlatform.AWS_AGENT_SDK,
            "bedrock": AgentPlatform.AWS_AGENT_SDK,
            "aws_agent_sdk": AgentPlatform.AWS_AGENT_SDK,
            "google_cloud": AgentPlatform.GOOGLE_ADK,
            "gcp": AgentPlatform.GOOGLE_ADK,
            "vertex_ai": AgentPlatform.GOOGLE_ADK,
            "google_adk": AgentPlatform.GOOGLE_ADK,
        }
        return aliases.get(raw, raw)


@dataclass
class AgentSpec:
    """Declarative specification for an AI agent, independent of SDK/platform."""

    name: str
    role: str
    instructions: str
    platform: str = AgentPlatform.MICROSOFT_FOUNDRY
    llm_config: LLMConfig = field(default_factory=LLMConfig)
    data_sources: list[ConnectionConfig] = field(default_factory=list)
    tools: list[AgentTool] = field(default_factory=list)
    memory_enabled: bool = True
    foundry_config: dict[str, Any] = field(default_factory=dict)
    context_provider: Callable[[str, str, str, list[DataSourceToolkit]], str] | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentResult:
    """Standardized result returned by any platform adapter."""

    agent_name: str
    platform: str
    thread_id: str
    run_id: str
    output: str
    provider: str
    model: str
    usage: dict[str, int] = field(default_factory=dict)
    steps: list[dict[str, Any]] = field(default_factory=list)
    context_used: str = ""
    elapsed_ms: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)


class BaseAgent(ABC):
    """Platform-agnostic agent interface exposed by :class:`AgentFactory`."""

    def __init__(
        self,
        spec: AgentSpec,
        af: Any,
        llm_gateway: LLMGateway,
        memory: FoundryMemoryManager,
    ):
        self.spec = spec
        self.af = af
        self.llm_gateway = llm_gateway
        self.memory = memory
        self.toolkits: list[DataSourceToolkit] = [
            DataSourceToolkit(
                af,
                conn,
                governance=getattr(af, "governance", None),
                semantic_cache=getattr(af, "semantic_cache", None),
            )
            for conn in spec.data_sources
        ]
        self.tools: dict[str, AgentTool] = {t.name: t for t in spec.tools}
        for tk in self.toolkits:
            for t in tk.as_tools():
                self.tools[t.name] = t

    @property
    def name(self) -> str:
        return self.spec.name

    @property
    def platform(self) -> str:
        return self.spec.platform

    def reconfigure_llm(self, llm_config: LLMConfig) -> None:
        self.spec.llm_config = llm_config
        self.llm_gateway.reconfigure(llm_config)

    def invoke_tool(self, tool_name: str, **kwargs: Any) -> Any:
        tool = self.tools.get(tool_name)
        if tool is None:
            raise AgentFrontierError.unsupported(f"Tool {tool_name!r} is not registered on agent {self.name!r}")
        return tool.invoke(**kwargs)

    @abstractmethod
    def run(
        self,
        input_text: str,
        *,
        thread_id: str | None = None,
        actor_id: str = "anonymous",
        actor_role: str = "user",
        extra_context: str = "",
    ) -> AgentResult: ...

    def status(self) -> dict[str, Any]:
        return {
            "name": self.spec.name,
            "role": self.spec.role,
            "platform": self.spec.platform,
            "llm": self.llm_gateway.config.to_safe_dict(),
            "data_sources": [tk.source_name for tk in self.toolkits],
            "tools": list(self.tools.keys()),
            "memory_enabled": self.spec.memory_enabled,
        }

    # --- shared execution pipeline ---

    def _gather_context(self, input_text: str, actor_id: str, actor_role: str, extra_context: str) -> str:
        parts: list[str] = []
        if extra_context:
            parts.append(extra_context)
        if self.spec.context_provider is not None:
            ctx = self.spec.context_provider(input_text, actor_id, actor_role, self.toolkits)
            if ctx:
                parts.append(ctx)
        elif self.toolkits:
            summaries = [tk.list_datasets() for tk in self.toolkits]
            parts.append("CONNECTED DATA SOURCES:\n" + json.dumps(summaries, default=str))
        return "\n\n".join(parts)

    def _build_messages(
        self,
        input_text: str,
        thread_id: str,
        actor_id: str,
        actor_role: str,
        context_text: str,
        recalled_memories: list[str],
    ) -> list[LLMMessage]:
        msgs: list[LLMMessage] = [
            LLMMessage(
                role="system",
                content=(
                    f"{self.spec.instructions}\n\n"
                    f"Active Actor: {actor_id} (role={actor_role})\n"
                    f"Platform Runtime: {self.spec.platform}"
                ),
            )
        ]
        if recalled_memories:
            msgs.append(
                LLMMessage(
                    role="system",
                    content="RECALLED FOUNDRY MEMORY:\n" + "\n".join(f"- {m}" for m in recalled_memories),
                    metadata={"is_memory": True},
                )
            )
        if context_text:
            msgs.append(
                LLMMessage(
                    role="system",
                    content=f"LIVE AGENTFRONTIER DATA CONTEXT:\n{context_text}",
                    metadata={"is_context": True},
                )
            )
        if self.spec.memory_enabled:
            history = self.memory.store.get_messages(thread_id, limit=12)
            for h in history:
                if h.role in ("user", "assistant"):
                    msgs.append(LLMMessage(role=h.role, content=h.content))
        msgs.append(LLMMessage(role="user", content=input_text))
        return msgs


class MicrosoftFoundryAgentAdapter(BaseAgent):
    """Microsoft Foundry / Microsoft Agent Framework adapter.

    Implements Foundry Threads, Runs, RunSteps, Episodic/Semantic Memory recall,
    AgentFrontier data-context injection, and LLMGateway invocation.
    """

    def run(
        self,
        input_text: str,
        *,
        thread_id: str | None = None,
        actor_id: str = "anonymous",
        actor_role: str = "user",
        extra_context: str = "",
    ) -> AgentResult:
        t0 = time.perf_counter()
        tid = self.memory.ensure_thread(thread_id, actor_id=actor_id, actor_role=actor_role)
        run_id = f"run_{uuid.uuid4().hex[:12]}"
        steps: list[dict[str, Any]] = []

        run_record = FoundryRunRecord(
            run_id=run_id,
            thread_id=tid,
            agent_name=self.name,
            platform=self.platform,
            status="in_progress",
            started_at=time.time(),
            metadata={"actor_id": actor_id, "actor_role": actor_role, "foundry_config": self.spec.foundry_config},
        )

        # Step 1: Record user turn in Foundry Thread
        if self.spec.memory_enabled:
            self.memory.store.add_message(tid, "user", input_text, actor_id=actor_id, actor_role=actor_role)
        steps.append({"step": "foundry_thread_append", "thread_id": tid, "role": "user"})

        # Step 2: Recall relevant episodic & semantic memory
        recalled_items = (
            self.memory.recall(input_text, actor_id=actor_id, limit=6) if self.spec.memory_enabled else []
        )
        recalled_texts = [f"[{m.namespace}:{m.key}] {m.content}" for m in recalled_items]
        steps.append({"step": "foundry_memory_recall", "recalled_count": len(recalled_texts)})

        # Step 3: Fetch live data context via AgentFrontier
        context_text = self._gather_context(input_text, actor_id, actor_role, extra_context)
        steps.append({
            "step": "agentfrontier_data_context",
            "sources": [tk.source_name for tk in self.toolkits],
            "context_chars": len(context_text),
        })

        # Step 4: Call LLM via AgentFrontier LLMGateway (with SemanticCache)
        messages = self._build_messages(input_text, tid, actor_id, actor_role, context_text, recalled_texts)
        c_scope = CacheScope(
            principal=actor_id,
            purpose=f"{self.name}:{actor_role}",
            model_version=f"{self.spec.llm_config.provider}:{self.spec.llm_config.resolved_model()}",
        )
        llm_resp: LLMResponse = self.llm_gateway.complete(messages, self.spec.llm_config, cache_scope=c_scope)
        steps.append({
            "step": "agentfrontier_llm_complete",
            "provider": llm_resp.provider,
            "model": llm_resp.model,
            "cache_hit": llm_resp.cache_hit,
            "latency_ms": llm_resp.latency_ms,
        })

        # Step 5: Persist assistant response & episodic trace in Foundry Memory
        if self.spec.memory_enabled:
            self.memory.store.add_message(
                tid,
                "assistant",
                llm_resp.content,
                actor_id=self.name,
                actor_role="agent",
                metadata={"run_id": run_id, "provider": llm_resp.provider, "model": llm_resp.model},
            )
            self.memory.remember_episode(
                key=f"{self.name}:{actor_id}",
                summary=f"Q: {input_text[:120]} -> A: {llm_resp.content[:180]}",
                actor_id=actor_id,
                metadata={"run_id": run_id, "thread_id": tid},
            )

        run_record.status = "completed"
        run_record.completed_at = time.time()
        run_record.steps = steps
        self.memory.store.record_run(run_record)

        gov = getattr(self.af, "governance", None)
        return AgentResult(
            agent_name=self.name,
            platform=self.platform,
            thread_id=tid,
            run_id=run_id,
            output=llm_resp.content,
            provider=llm_resp.provider,
            model=llm_resp.model,
            usage=llm_resp.usage,
            steps=steps,
            context_used=context_text,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
            metadata={"foundry_resource": self.spec.foundry_config.get("project_name", "local-foundry-sim")},
            diagnostics={
                **llm_resp.diagnostics,
                "governance_applied": gov is not None,
                "governance_masked_total": getattr(gov, "masked", 0) if gov is not None else 0,
            },
        )


class LangGraphAgentAdapter(BaseAgent):
    """LangChain/LangGraph state-graph style adapter backed by AgentFrontier."""

    def run(
        self,
        input_text: str,
        *,
        thread_id: str | None = None,
        actor_id: str = "anonymous",
        actor_role: str = "user",
        extra_context: str = "",
    ) -> AgentResult:
        t0 = time.perf_counter()
        tid = self.memory.ensure_thread(thread_id, actor_id=actor_id, actor_role=actor_role)
        run_id = f"lg_{uuid.uuid4().hex[:12]}"
        if self.spec.memory_enabled:
            self.memory.store.add_message(tid, "user", input_text, actor_id=actor_id, actor_role=actor_role)
        context_text = self._gather_context(input_text, actor_id, actor_role, extra_context)
        recalled = [f"[{m.namespace}] {m.content}" for m in self.memory.recall(input_text, actor_id=actor_id, limit=5)]
        messages = self._build_messages(input_text, tid, actor_id, actor_role, context_text, recalled)
        llm_resp = self.llm_gateway.complete(messages, self.spec.llm_config)
        if self.spec.memory_enabled:
            self.memory.store.add_message(tid, "assistant", llm_resp.content, actor_id=self.name, actor_role="agent")
        steps = [
            {"node": "retrieve_context", "context_chars": len(context_text)},
            {"node": "agent_llm", "provider": llm_resp.provider, "model": llm_resp.model},
        ]
        return AgentResult(
            agent_name=self.name,
            platform=self.platform,
            thread_id=tid,
            run_id=run_id,
            output=llm_resp.content,
            provider=llm_resp.provider,
            model=llm_resp.model,
            usage=llm_resp.usage,
            steps=steps,
            context_used=context_text,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )


class GoogleADKAgentAdapter(LangGraphAgentAdapter):
    """Google Agent SDK / ADK style adapter backed by AgentFrontier."""


class AWSAgentSDKAdapter(LangGraphAgentAdapter):
    """AWS Agent SDK (Bedrock/Strands) style adapter backed by AgentFrontier."""


class AgentFactory:
    """Factory that instantiates platform-specific agents from platform-agnostic :class:`AgentSpec`."""

    def __init__(
        self,
        af: Any,
        llm_gateway: LLMGateway | None = None,
        memory: FoundryMemoryManager | None = None,
    ):
        self.af = af
        self.llm_gateway = llm_gateway or LLMGateway()
        self.memory = memory or FoundryMemoryManager()
        self._registry: dict[str, type[BaseAgent]] = {
            AgentPlatform.MICROSOFT_FOUNDRY: MicrosoftFoundryAgentAdapter,
            AgentPlatform.LANGGRAPH: LangGraphAgentAdapter,
            AgentPlatform.GOOGLE_ADK: GoogleADKAgentAdapter,
            AgentPlatform.AWS_AGENT_SDK: AWSAgentSDKAdapter,
        }

    def register_platform(self, platform: str, adapter_cls: type[BaseAgent]) -> None:
        self._registry[platform.lower()] = adapter_cls

    @property
    def supported_platforms(self) -> list[str]:
        return list(self._registry.keys())

    def create(self, spec: AgentSpec) -> BaseAgent:
        key = AgentPlatform.normalize(spec.platform)
        adapter_cls = self._registry.get(key)
        if adapter_cls is None:
            raise AgentFrontierError.unsupported(
                f"Unsupported agent platform {spec.platform!r}. Supported: {', '.join(self.supported_platforms)}"
            )
        # Automatically pick FoundryCacheStore for microsoft_foundry, else MemoryCacheStore
        if getattr(self.af, "semantic_cache", None) is None:
            store = FoundryCacheStore(self.memory) if key == AgentPlatform.MICROSOFT_FOUNDRY else MemoryCacheStore()
            self.llm_gateway.semantic_cache = SemanticCache(store)
        # Eagerly build Knowledge Graph once for all data sources used by the agent
        if spec.data_sources and hasattr(self.af, "build_knowledge_graphs"):
            self.af.build_knowledge_graphs(spec.data_sources)
        return adapter_cls(spec=spec, af=self.af, llm_gateway=self.llm_gateway, memory=self.memory)

    def create_orchestrator(
        self,
        specs: list[AgentSpec],
        strategy: str = "supervisor",
        router: Callable[[str, dict[str, BaseAgent]], str] | None = None,
    ) -> "MultiAgentOrchestrator":
        from .orchestrator import MultiAgentOrchestrator

        agents = [self.create(s) for s in specs]
        return MultiAgentOrchestrator(agents=agents, strategy=strategy, memory=self.memory, router=router)
