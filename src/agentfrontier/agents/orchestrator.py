"""Multi-agent orchestration engine for AgentFrontier."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from ..errors import AgentFrontierError
from .factory import AgentResult, BaseAgent
from .llm import LLMConfig
from .memory import FoundryMemoryManager


@dataclass
class OrchestrationResult:
    strategy: str
    final_output: str
    agent_results: list[AgentResult] = field(default_factory=list)
    thread_id: str = ""
    elapsed_ms: int = 0


class MultiAgentOrchestrator:
    """Coordinates multiple :class:`BaseAgent` instances created via :class:`AgentFactory`.

    Supported strategies:
      - ``supervisor``: Routes to the best specialist agent (using custom ``router`` or keyword/role match),
        optionally falling back to the first agent.
      - ``pipeline``: Runs agents sequentially, passing each agent's output as ``extra_context`` to the next.
      - ``router``: Alias for explicit routing.
    """

    def __init__(
        self,
        agents: list[BaseAgent],
        strategy: str = "supervisor",
        memory: FoundryMemoryManager | None = None,
        router: Callable[[str, dict[str, BaseAgent]], str] | None = None,
    ):
        if not agents:
            raise AgentFrontierError.invalid_config("MultiAgentOrchestrator requires at least one agent")
        self.agents: dict[str, BaseAgent] = {a.name: a for a in agents}
        self._order: list[str] = [a.name for a in agents]
        self.strategy = strategy
        self.memory = memory or agents[0].memory
        self.router = router

    def reconfigure_llm(self, llm_config: LLMConfig) -> None:
        for agent in self.agents.values():
            agent.reconfigure_llm(llm_config)

    def run(
        self,
        input_text: str,
        *,
        target_agent: str | None = None,
        thread_id: str | None = None,
        actor_id: str = "anonymous",
        actor_role: str = "user",
        extra_context: str = "",
    ) -> OrchestrationResult:
        t0 = time.perf_counter()
        tid = self.memory.ensure_thread(thread_id, actor_id=actor_id, actor_role=actor_role)

        if target_agent:
            agent = self.agents.get(target_agent)
            if agent is None:
                raise AgentFrontierError.invalid_config(f"Unknown agent {target_agent!r}")
            res = agent.run(input_text, thread_id=tid, actor_id=actor_id, actor_role=actor_role,
                            extra_context=extra_context)
            return OrchestrationResult(
                strategy=self.strategy,
                final_output=res.output,
                agent_results=[res],
                thread_id=tid,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

        if self.strategy == "pipeline":
            results: list[AgentResult] = []
            ctx = extra_context
            for name in self._order:
                res = self.agents[name].run(
                    input_text,
                    thread_id=tid,
                    actor_id=actor_id,
                    actor_role=actor_role,
                    extra_context=ctx,
                )
                results.append(res)
                ctx = f"{ctx}\n\n[{name} output]:\n{res.output}".strip()
            return OrchestrationResult(
                strategy="pipeline",
                final_output=results[-1].output,
                agent_results=results,
                thread_id=tid,
                elapsed_ms=int((time.perf_counter() - t0) * 1000),
            )

        # supervisor / router
        chosen_name = self.router(input_text, self.agents) if self.router else self._default_route(input_text)
        chosen = self.agents.get(chosen_name) or self.agents[self._order[0]]
        res = chosen.run(input_text, thread_id=tid, actor_id=actor_id, actor_role=actor_role,
                         extra_context=extra_context)
        return OrchestrationResult(
            strategy=self.strategy,
            final_output=res.output,
            agent_results=[res],
            thread_id=tid,
            elapsed_ms=int((time.perf_counter() - t0) * 1000),
        )

    def _default_route(self, input_text: str) -> str:
        lower = input_text.lower()
        for name, agent in self.agents.items():
            role_words = [w for w in agent.spec.role.lower().split() if len(w) > 3]
            if any(w in lower for w in role_words):
                return name
        return self._order[0]

    def status(self) -> dict[str, Any]:
        return {
            "strategy": self.strategy,
            "agents": [self.agents[n].status() for n in self._order],
        }
