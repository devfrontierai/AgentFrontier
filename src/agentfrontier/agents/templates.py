"""Architecture templates and declarative spec runner/deployer for AgentFrontier CLI."""

from __future__ import annotations

import json
import re
import urllib.request
from pathlib import Path
from typing import Any

from ..errors import AgentFrontierError
from ..governance import Governance, RuleClassifier, RulePDP
from ..model import ConnectionConfig
from ..secrets import AzureKeyVaultSecretResolver
from .auth import MCPAuthConfig, MCPAuthMode
from .deploy import DeploymentConfig, DeploymentResult
from .factory import AgentPlatform, AgentSpec, BaseAgent
from .llm import LLMConfig, LLMGateway, LLMMessage
from .memory import SQLiteMemoryStore
from .orchestrator import MultiAgentOrchestrator

VALID_AGENT_AUTH_MODES = ("entra", "api_key", "oauth2", "none")
VALID_AGENT_TYPES = ("conversational", "autonomous")

ARCHITECTURE_PATTERNS: dict[str, dict[str, Any]] = {
    "single-analyst": {
        "mode": "single",
        "strategy": "single",
        "description": "Single governed NL2SQL & Q&A agent for direct database exploration and answering.",
        "when_to_use": "Simple Q&A, single-domain reporting, or direct lookups without multi-step workflows.",
    },
    "multi-reconciler": {
        "mode": "multi",
        "strategy": "supervisor",
        "description": "Supervisor orchestrating Data Collector, Reconciliation Auditor, and Notification/QA specialists.",
        "when_to_use": "Cross-checking, reconciling, auditing, comparing, or monitoring records across tables or sources.",
    },
    "multi-pipeline": {
        "mode": "multi",
        "strategy": "pipeline",
        "description": "Sequential pipeline of Ingestion/Query, Transformation/Validation, and Delivery/Reporting agents.",
        "when_to_use": "Staged workflows, ETL-style processing, multi-step verification, or sequential approvals.",
    },
    "multi-router": {
        "mode": "multi",
        "strategy": "router",
        "description": "Triage router dispatching user requests to domain-specific specialist agents.",
        "when_to_use": "Multi-department support, intent routing, or distinct user personas (e.g., customer vs admin).",
    },
}

TEMPLATES: dict[str, dict[str, Any]] = {
    "single-analyst": {
        "description": "Single read-only data analyst agent using Knowledge Graph NL2SQL and GovernedSessionSQL.",
        "mode": "single",
        "strategy": "supervisor",
        "agents": [
            {
                "name": "data-analyst",
                "role": "data analyst query insights",
                "instructions": (
                    "You are a careful data analyst. Do NOT guess table or column names. "
                    "Use AgentFrontier's Knowledge Graph tools (list_sources, generate_sql, run_query) "
                    "to generate policy-governed SQL and answer accurately from live data."
                ),
            }
        ],
    },
    "multi-reconciler": {
        "description": "Multi-agent supervisor orchestrator (concierge, auditor, reconciliation analyst) across 1+ sources.",
        "mode": "multi",
        "strategy": "supervisor",
        "agents": [
            {
                "name": "user-concierge",
                "role": "user support status notifications",
                "instructions": (
                    "You assist end users with their records and status. Use list_sources, generate_sql, "
                    "and run_query to fetch governed data without guessing table or column names."
                ),
            },
            {
                "name": "domain-auditor",
                "role": "audit compliance discrepancy review",
                "instructions": (
                    "You audit records across sources for compliance and discrepancies. Always use "
                    "generate_sql and run_query via AgentFrontier."
                ),
            },
            {
                "name": "reconciliation-analyst",
                "role": "reconciliation analyst mismatch summary",
                "instructions": (
                    "You reconcile records across connected data sources and summarize mismatches, "
                    "missing entries, and recommended next actions."
                ),
            },
        ],
    },
    "multi-pipeline": {
        "description": "Sequential multi-agent pipeline (extractor -> validator -> summarizer).",
        "mode": "multi",
        "strategy": "pipeline",
        "agents": [
            {
                "name": "data-extractor",
                "role": "extract records metadata",
                "instructions": "Extract relevant records from connected sources using generate_sql and run_query.",
            },
            {
                "name": "policy-validator",
                "role": "validate anomalies discrepancies",
                "instructions": "Validate extracted records for anomalies, missing links, or policy violations.",
            },
            {
                "name": "executive-summarizer",
                "role": "summarize findings recommendations",
                "instructions": "Produce a concise, grounded executive summary of findings and next steps.",
            },
        ],
    },
}

DEFAULT_POLICY = {
    "version": "1.0",
    "defaultDecision": "allow",
    "rules": [
        {
            "id": "mask-common-pii",
            "effect": "allow",
            "match": {"action": ["query", "sample"]},
            "obligations": [
                {
                    "type": "mask",
                    "fields": ["email", "phone", "ssn", "dob", "policy_number"],
                    "method": "partial",
                    "keep": 4,
                }
            ],
        }
    ],
}

RUNNER_PY = '''"""Minimal AgentFrontier runner generated from agent.spec.json."""

import sys
from pathlib import Path
from agentfrontier.agents.templates import build_from_spec

af, target = build_from_spec(Path(__file__).parent / "agent.spec.json")
question = " ".join(sys.argv[1:]) or "Summarize available data sources."
res = target.run(question, actor_id="cli-user", actor_role="user")
print(res.final_output if hasattr(res, "final_output") else res.output)
'''


def resolve_spec_path(spec_or_dir: str | Path) -> Path:
    p = Path(spec_or_dir)
    if p.is_dir():
        p = p / "agent.spec.json"
    if not p.exists():
        raise AgentFrontierError.invalid_config(f"Agent spec file not found: {p}")
    return p


def load_agent_spec(spec_or_dir: str | Path) -> tuple[Path, dict[str, Any]]:
    path = resolve_spec_path(spec_or_dir)
    return path, json.loads(path.read_text(encoding="utf-8"))


def save_agent_spec(path: Path, spec: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(spec, indent=2), encoding="utf-8")


def _portal_url_for_platform(platform: str, project_name: str, endpoint: str | None) -> str:
    norm = AgentPlatform.normalize(platform)
    if norm == AgentPlatform.MICROSOFT_FOUNDRY:
        proj = project_name
        if endpoint and "/api/projects/" in endpoint:
            proj = endpoint.split("/api/projects/", 1)[1].strip("/").split("/")[0] or project_name
        return f"https://ai.azure.com/?project={proj}"
    if norm == AgentPlatform.AWS_AGENT_SDK:
        return f"https://console.aws.amazon.com/bedrock/home#/agents?project={project_name}"
    if norm == AgentPlatform.GOOGLE_ADK:
        return f"https://console.cloud.google.com/vertex-ai?project={project_name}"
    return endpoint or f"http://localhost:8000/agents/{project_name}"


def _sync_config_and_deploy(out_dir: Path, spec: dict[str, Any]) -> tuple[Path, Path]:
    """Write/update config.json and deploy.json from agent.spec.json."""
    config_path = out_dir / "config.json"
    deploy_path = out_dir / "deploy.json"

    existing_config: dict[str, Any] = {}
    if config_path.exists():
        existing_config = json.loads(config_path.read_text(encoding="utf-8"))
    existing_deploy: dict[str, Any] = {}
    if deploy_path.exists():
        existing_deploy = json.loads(deploy_path.read_text(encoding="utf-8"))

    foundry = spec.get("foundry") or {}
    agent_auth = spec.get("agent_auth") or existing_config.get("agent_auth") or {"provider": "entra"}

    config_data = {
        **existing_config,
        "schema_version": "1.0",
        "agent_name": spec.get("name", "agentfrontier-agent"),
        "description": spec.get("description", ""),
        "agent_type": spec.get("agent_type", "conversational"),
        "agent_auth": agent_auth,
        "llm": spec.get("llm") or {"provider": "mock", "model": ""},
        "keyvault_url": foundry.get("keyvault_url", ""),
        "data_sources": spec.get("data_sources", []),
        "policy_file": spec.get("policy_file", "policy.json"),
    }
    config_path.write_text(json.dumps(config_data, indent=2), encoding="utf-8")

    deploy_data = {
        **existing_deploy,
        "schema_version": "1.0",
        "name": spec.get("name", "agentfrontier-agent"),
        "platform": spec.get("platform", AgentPlatform.MICROSOFT_FOUNDRY),
        "environment": existing_deploy.get("environment", "dev"),
        "project_name": foundry.get("project_name") or f"{spec.get('name', 'agent')}-foundry",
        "endpoint": foundry.get("endpoint", ""),
        "agent_type": spec.get("agent_type", "conversational"),
        "mode": spec.get("mode", "single"),
        "strategy": spec.get("strategy", "single"),
        "agent_auth": agent_auth,
        "mcp": {
            "server_url": foundry.get("mcp_server_url", ""),
            "project_connection_id": foundry.get("mcp_project_connection_id", ""),
            "auth_mode": "multi" if foundry.get("mcp_project_connection_id") else "entra_id",
        },
        "keyvault_url": foundry.get("keyvault_url", ""),
        "governance": spec.get("governance") or {"policy_file": spec.get("policy_file", "policy.json")},
        "agents": [a.get("name") for a in spec.get("agents", [])],
    }
    deploy_path.write_text(json.dumps(deploy_data, indent=2), encoding="utf-8")
    return config_path, deploy_path


def init_agent_project(
    target_dir: str | Path,
    *,
    name: str,
    description: str = "",
    template: str = "single-analyst",
    platform: str = AgentPlatform.MICROSOFT_FOUNDRY,
    auth_mode: str = "entra",
    agent_type: str = "conversational",
    mode: str | None = None,
    llm_provider: str = "mock",
    llm_model: str = "",
    project_name: str | None = None,
    endpoint: str = "",
) -> dict[str, Any]:
    tmpl = TEMPLATES.get(template)
    if tmpl is None:
        raise AgentFrontierError.invalid_config(
            f"Unknown template {template!r}. Available: {', '.join(TEMPLATES.keys())}"
        )
    normalized_auth = (auth_mode or "entra").strip().lower()
    if normalized_auth not in VALID_AGENT_AUTH_MODES:
        raise AgentFrontierError.invalid_config(
            f"Unknown auth mode {auth_mode!r}. Valid: {', '.join(VALID_AGENT_AUTH_MODES)}"
        )
    normalized_type = (agent_type or "conversational").strip().lower()
    if normalized_type not in VALID_AGENT_TYPES:
        raise AgentFrontierError.invalid_config(
            f"Unknown agent_type {agent_type!r}. Valid: {', '.join(VALID_AGENT_TYPES)}"
        )

    out_dir = Path(target_dir)
    out_dir.mkdir(parents=True, exist_ok=True)

    resolved_mode = mode or tmpl["mode"]
    agents = [dict(a) for a in tmpl["agents"]]
    if resolved_mode == "single" and len(agents) > 1:
        agents = [agents[0]]
    if resolved_mode == "single" and len(agents) == 1:
        agents[0]["name"] = name

    spec = {
        "schema_version": "1.0",
        "name": name,
        "description": description,
        "template": template,
        "platform": platform,
        "agent_type": normalized_type,
        "mode": resolved_mode,
        "strategy": tmpl["strategy"],
        "agent_auth": {
            "provider": normalized_auth,
            "required": normalized_auth != "none",
        },
        "llm": {
            "provider": llm_provider,
            "model": llm_model,
        },
        "foundry": {
            "project_name": project_name or f"{name}-foundry",
            "endpoint": endpoint,
            "mcp_server_url": "",
            "mcp_project_connection_id": "",
            "keyvault_url": "",
        },
        "policy_file": "policy.json",
        "governance": {"source": "default", "policy_file": "policy.json"},
        "memory_db": "foundry_memory.db",
        "data_sources": [],
        "agents": agents,
    }

    spec_path = out_dir / "agent.spec.json"
    policy_path = out_dir / "policy.json"
    runner_path = out_dir / "run.py"

    save_agent_spec(spec_path, spec)
    policy_path.write_text(json.dumps(DEFAULT_POLICY, indent=2), encoding="utf-8")
    runner_path.write_text(RUNNER_PY, encoding="utf-8")
    config_path, deploy_path = _sync_config_and_deploy(out_dir, spec)

    return {
        "created": True,
        "name": name,
        "description": description,
        "directory": str(out_dir.resolve()),
        "spec_file": str(spec_path.resolve()),
        "config_file": str(config_path.resolve()),
        "deploy_file": str(deploy_path.resolve()),
        "policy_file": str(policy_path.resolve()),
        "runner_file": str(runner_path.resolve()),
        "auth_mode": normalized_auth,
        "agent_type": normalized_type,
        "mode": resolved_mode,
        "platform": platform,
        "agents": [a["name"] for a in agents],
    }


def add_source_to_spec(
    spec_or_dir: str | Path,
    *,
    source_id: str,
    source_type: str,
    properties: dict[str, Any],
    auth: dict[str, Any] | None = None,
) -> dict[str, Any]:
    path, spec = load_agent_spec(spec_or_dir)
    conn_doc: dict[str, Any] = {"id": source_id, "type": source_type, "properties": properties}
    if auth:
        conn_doc["auth"] = auth
    # Validate via ConnectionConfig
    ConnectionConfig.from_json(conn_doc)
    sources = [s for s in spec.get("data_sources", []) if s.get("id") != source_id]
    sources.append(conn_doc)
    spec["data_sources"] = sources
    save_agent_spec(path, spec)
    return {"spec_file": str(path), "source_added": source_id, "total_sources": len(sources)}


def add_role_to_spec(
    spec_or_dir: str | Path,
    *,
    name: str,
    role: str,
    instructions: str,
) -> dict[str, Any]:
    path, spec = load_agent_spec(spec_or_dir)
    agents = [a for a in spec.get("agents", []) if a.get("name") != name]
    agents.append({"name": name, "role": role, "instructions": instructions})
    spec["agents"] = agents
    if len(agents) > 1:
        spec["mode"] = "multi"
    save_agent_spec(path, spec)
    return {"spec_file": str(path), "role_added": name, "mode": spec["mode"], "total_agents": len(agents)}


def build_from_spec(spec_or_dir: str | Path) -> tuple[Any, BaseAgent | MultiAgentOrchestrator]:
    from ..sdk import AgentFrontier

    path, spec = load_agent_spec(spec_or_dir)
    base_dir = path.parent

    foundry_cfg = spec.get("foundry") or {}
    kv_url = (foundry_cfg.get("keyvault_url") or "").strip()
    resolvers = [AzureKeyVaultSecretResolver(kv_url)] if kv_url else []

    gov = None
    pol_rel = spec.get("policy_file")
    if pol_rel:
        pol_path = base_dir / pol_rel
        if pol_path.exists():
            gov = Governance(
                RulePDP.from_file(pol_path),
                subject=spec.get("name", "agent"),
                purpose="agent_execution",
                classifier=RuleClassifier.builtin(),
            )

    llm_doc = spec.get("llm") or {}
    llm_cfg = LLMConfig(
        provider=llm_doc.get("provider") or "mock",
        model=llm_doc.get("model") or None,
        api_key=llm_doc.get("api_key") or None,
        base_url=foundry_cfg.get("endpoint") or None if llm_doc.get("provider") == "foundry" else None,
    )

    af = AgentFrontier(secret_resolvers=resolvers, governance=gov, llm_config=llm_cfg)
    mem_db = spec.get("memory_db")
    mem_store = SQLiteMemoryStore(base_dir / mem_db) if mem_db else None
    factory = af.agent_factory(llm_config=llm_cfg, memory_store=mem_store)

    data_sources = [ConnectionConfig.from_json(c) for c in spec.get("data_sources", [])]
    platform = spec.get("platform") or AgentPlatform.MICROSOFT_FOUNDRY
    agent_specs = [
        AgentSpec(
            name=a["name"],
            role=a.get("role", a["name"]),
            instructions=a["instructions"],
            platform=platform,
            llm_config=llm_cfg,
            data_sources=data_sources,
            foundry_config=foundry_cfg,
        )
        for a in spec.get("agents", [])
    ]
    if not agent_specs:
        raise AgentFrontierError.invalid_config("agent.spec.json defines no agents")

    mode = (spec.get("mode") or ("multi" if len(agent_specs) > 1 else "single")).lower()
    if mode == "single" and len(agent_specs) == 1:
        return af, factory.create(agent_specs[0])
    return af, factory.create_orchestrator(agent_specs, strategy=spec.get("strategy", "supervisor"))


def add_datasource_from_config(
    spec_or_dir: str | Path,
    *,
    source_type: str = "postgresql",
    connection_config_path: str | Path | None = None,
    source_id: str | None = None,
    properties: dict[str, Any] | None = None,
    auth: dict[str, Any] | None = None,
    keyvault_url: str | None = None,
    password_secret: str | None = None,
) -> dict[str, Any]:
    """Add or update a datasource in agent.spec.json + config.json from a config file or properties."""
    path, spec = load_agent_spec(spec_or_dir)
    loaded: dict[str, Any] = {}
    if connection_config_path:
        cfg_file = Path(connection_config_path)
        if not cfg_file.exists():
            raise AgentFrontierError.invalid_config(f"Connection config file not found: {cfg_file}")
        loaded = json.loads(cfg_file.read_text(encoding="utf-8"))

    resolved_type = source_type or loaded.get("type") or "postgresql"
    resolved_id = source_id or loaded.get("id") or loaded.get("name") or f"{resolved_type}_db"

    if "properties" in loaded and isinstance(loaded["properties"], dict):
        merged_props = dict(loaded["properties"])
    else:
        merged_props = {
            k: v
            for k, v in loaded.items()
            if k not in {"id", "name", "type", "auth", "keyvault_url", "password_secret"}
        }
    if properties:
        merged_props.update(properties)

    resolved_kv = keyvault_url or loaded.get("keyvault_url") or ""
    if resolved_kv:
        spec.setdefault("foundry", {})["keyvault_url"] = resolved_kv

    resolved_secret = password_secret or loaded.get("password_secret")
    if resolved_secret:
        merged_props["password"] = f"${{akv:{resolved_secret}}}"

    resolved_auth = auth if auth is not None else loaded.get("auth")
    if resolved_auth is None and resolved_type == "postgresql":
        resolved_auth = {
            "method": "username_password",
            "username": merged_props.get("user") or merged_props.get("username") or "pgadmin",
            "password": merged_props.get("password") or "${akv:pg-password}",
        }
    add_source_to_spec(
        path,
        source_id=resolved_id,
        source_type=resolved_type,
        properties=merged_props,
        auth=resolved_auth,
    )
    _, updated_spec = load_agent_spec(path)
    if resolved_kv:
        updated_spec.setdefault("foundry", {})["keyvault_url"] = resolved_kv
        save_agent_spec(path, updated_spec)
    config_path, deploy_path = _sync_config_and_deploy(path.parent, updated_spec)
    return {
        "added": True,
        "source_id": resolved_id,
        "source_type": resolved_type,
        "keyvault_url": resolved_kv,
        "data_sources": [ds["id"] for ds in updated_spec.get("data_sources", [])],
        "spec_file": str(path),
        "config_file": str(config_path),
        "deploy_file": str(deploy_path),
    }


def delete_datasources(
    spec_or_dir: str | Path,
    *,
    source_ids: list[str],
) -> dict[str, Any]:
    """Delete one or more datasources from agent.spec.json and config.json."""
    path, spec = load_agent_spec(spec_or_dir)
    targets = {s.strip() for s in source_ids if s and s.strip()}
    if not targets:
        raise AgentFrontierError.invalid_config("At least one datasource id must be provided.")
    existing = spec.get("data_sources") or []
    kept = [ds for ds in existing if ds.get("id") not in targets]
    removed = [ds.get("id") for ds in existing if ds.get("id") in targets]
    spec["data_sources"] = kept
    save_agent_spec(path, spec)
    config_path, deploy_path = _sync_config_and_deploy(path.parent, spec)
    return {
        "removed": removed,
        "remaining": [ds.get("id") for ds in kept],
        "spec_file": str(path),
        "config_file": str(config_path),
        "deploy_file": str(deploy_path),
    }


def _heuristic_orchestration_plan(task_text: str, data_sources: list[dict[str, Any]]) -> dict[str, Any]:
    """Deterministic analyzer when LLM provider is 'mock' or unavailable."""
    lower = task_text.lower()
    reconcile_kw = ("reconcil", "compare", "audit", "mismatch", "discrepanc", "cross-check", "cross check", "monitor")
    pipeline_kw = ("pipeline", "ingest", "etl", "stage", "workflow", "step-by-step", "verify and notify", "transform")
    router_kw = ("route", "triage", "persona", "portal", "department", "customer and admin", "patient and")
    multi_kw = ("multi", "multiple agents", "specialist", "notify", "notification", "alert")

    if any(k in lower for k in reconcile_kw):
        pattern = "multi-reconciler"
        agents = [
            {
                "name": "data_collector",
                "role": "Data Collector",
                "instructions": f"Fetch governed records from configured data sources for task: {task_text}",
            },
            {
                "name": "reconciliation_auditor",
                "role": "Reconciliation Auditor",
                "instructions": f"Compare records, detect discrepancies, and summarize findings for: {task_text}",
            },
            {
                "name": "notification_specialist",
                "role": "Notification & Q&A Specialist",
                "instructions": f"Format alerts/notifications and answer user questions for: {task_text}",
            },
        ]
    elif any(k in lower for k in pipeline_kw):
        pattern = "multi-pipeline"
        agents = [
            {
                "name": "ingestion_agent",
                "role": "Data Ingestion Analyst",
                "instructions": f"Query and gather governed source data for: {task_text}",
            },
            {
                "name": "validation_agent",
                "role": "Validation & Processing Agent",
                "instructions": f"Validate business rules and compute results for: {task_text}",
            },
            {
                "name": "delivery_agent",
                "role": "Reporting & Action Agent",
                "instructions": f"Produce final governed summary and actions for: {task_text}",
            },
        ]
    elif any(k in lower for k in router_kw) or len(data_sources) > 1 or any(k in lower for k in multi_kw):
        pattern = "multi-router" if any(k in lower for k in router_kw) else "multi-reconciler"
        agents = [
            {
                "name": "triage_coordinator",
                "role": "Triage & Routing Coordinator",
                "instructions": f"Classify user intent and delegate to domain specialists for: {task_text}",
            },
            {
                "name": "domain_specialist",
                "role": "Governed Domain Analyst",
                "instructions": f"Execute governed queries and answer domain questions for: {task_text}",
            },
        ]
    else:
        pattern = "single-analyst"
        agents = [
            {
                "name": "primary_analyst",
                "role": "Governed Domain Analyst",
                "instructions": f"Use AgentFrontier governed NL2SQL and data tools to fulfill: {task_text}",
            }
        ]

    meta = ARCHITECTURE_PATTERNS[pattern]
    return {
        "pattern": pattern,
        "mode": meta["mode"],
        "strategy": meta["strategy"],
        "rationale": f"Selected {pattern} ({meta['mode']}/{meta['strategy']}) based on task requirements.",
        "agents": agents,
    }


def analyze_task_and_orchestrate(
    spec_or_dir: str | Path,
    *,
    task_text: str | None = None,
    spec_file: str | Path | None = None,
) -> dict[str, Any]:
    """Analyze an English task/spec using AgentFrontier SDK + ARCHITECTURE_PATTERNS and update agent orchestration."""
    path, spec = load_agent_spec(spec_or_dir)
    if spec_file:
        sf = Path(spec_file)
        if not sf.exists():
            raise AgentFrontierError.invalid_config(f"Task spec file not found: {sf}")
        resolved_task = sf.read_text(encoding="utf-8").strip()
    else:
        resolved_task = (task_text or "").strip()

    if not resolved_task:
        raise AgentFrontierError.invalid_config("Provide either a task description string or --file <spec_file>.")

    llm_cfg = spec.get("llm") or {}
    provider = llm_cfg.get("provider", "mock")
    analysis_source = "deterministic"
    plan: dict[str, Any] | None = None

    if provider != "mock":
        try:
            gateway = LLMGateway(
                LLMConfig(
                    provider=provider,
                    model=llm_cfg.get("model") or "",
                    api_key=llm_cfg.get("api_key"),
                    endpoint=llm_cfg.get("endpoint"),
                )
            )
            prompt = (
                "You are the AgentFrontier Architecture Planner.\n"
                f"Available architecture patterns:\n{json.dumps(ARCHITECTURE_PATTERNS, indent=2)}\n\n"
                f"Configured data sources: {[ds.get('id') for ds in spec.get('data_sources', [])]}\n"
                f"Task specification:\n{resolved_task}\n\n"
                "Return ONLY valid JSON with keys: pattern (one of the catalog keys), "
                "mode ('single' or 'multi'), strategy ('single'|'supervisor'|'pipeline'|'router'), "
                "rationale, and agents (list of {name, role, instructions})."
            )
            resp = gateway.chat([LLMMessage(role="user", content=prompt)])
            match = re.search(r"\{.*\}", resp.content or "", re.S)
            if match:
                candidate = json.loads(match.group(0))
                if isinstance(candidate.get("agents"), list) and candidate["agents"]:
                    plan = candidate
                    analysis_source = "llm"
        except Exception:
            plan = None

    if plan is None:
        plan = _heuristic_orchestration_plan(resolved_task, spec.get("data_sources") or [])

    spec["task"] = resolved_task
    spec["template"] = plan.get("pattern", spec.get("template", "single-analyst"))
    spec["mode"] = plan.get("mode", "single")
    spec["strategy"] = plan.get("strategy", "single")
    spec["agents"] = plan["agents"]
    save_agent_spec(path, spec)
    config_path, deploy_path = _sync_config_and_deploy(path.parent, spec)

    return {
        "orchestrated": True,
        "task": resolved_task,
        "pattern": spec["template"],
        "mode": spec["mode"],
        "strategy": spec["strategy"],
        "analysis_source": analysis_source,
        "rationale": plan.get("rationale", ""),
        "agents": [a["name"] for a in spec["agents"]],
        "spec_file": str(path),
        "config_file": str(config_path),
        "deploy_file": str(deploy_path),
    }


def add_governance(
    spec_or_dir: str | Path,
    *,
    policy_file: str | Path | None = None,
    policy_endpoint: str | None = None,
) -> dict[str, Any]:
    """Attach governance policies from a local JSON file or remote policy endpoint."""
    path, spec = load_agent_spec(spec_or_dir)
    if not policy_file and not policy_endpoint:
        raise AgentFrontierError.invalid_config("Provide either --policy <file.json> or --policy-endpoint <url>.")

    if policy_endpoint:
        req = urllib.request.Request(policy_endpoint, headers={"Accept": "application/json"}, method="GET")
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8")
        policy_data = json.loads(raw)
        source_desc = policy_endpoint
    else:
        pf = Path(policy_file)  # type: ignore[arg-type]
        if not pf.exists():
            raise AgentFrontierError.invalid_config(f"Policy file not found: {pf}")
        policy_data = json.loads(pf.read_text(encoding="utf-8"))
        source_desc = str(pf.resolve())

    if not isinstance(policy_data, dict):
        raise AgentFrontierError.invalid_config("Governance policy payload must be a JSON object.")

    dest_policy = path.parent / "policy.json"
    dest_policy.write_text(json.dumps(policy_data, indent=2), encoding="utf-8")
    spec["policy_file"] = "policy.json"
    spec["governance"] = {
        "source": "endpoint" if policy_endpoint else "file",
        "policy_endpoint": policy_endpoint or "",
        "origin": source_desc,
        "policy_file": "policy.json",
        "rules_count": len(policy_data.get("rules", [])) if isinstance(policy_data.get("rules"), list) else 0,
    }
    save_agent_spec(path, spec)
    config_path, deploy_path = _sync_config_and_deploy(path.parent, spec)
    return {
        "governance_configured": True,
        "source": spec["governance"]["source"],
        "origin": source_desc,
        "rules_count": spec["governance"]["rules_count"],
        "policy_file": str(dest_policy.resolve()),
        "spec_file": str(path),
        "config_file": str(config_path),
        "deploy_file": str(deploy_path),
    }


def deploy_mcp_from_spec(
    spec_or_dir: str | Path,
    *,
    resource_group: str | None = None,
    acr_name: str | None = None,
    containerapp_env: str | None = None,
    containerapp_env_rg: str | None = None,
    environment: str = "prod",
    keyvault_url: str | None = None,
    endpoint: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Generate and deploy the dedicated 1-to-1 AgentFrontier MCP Container App for an agent."""
    from .mcp_deploy import deploy_dedicated_mcp_cloud_run, deploy_dedicated_mcp_container_app, generate_dedicated_mcp_bundle

    path, spec = load_agent_spec(spec_or_dir)
    deploy_json_path = path.parent / "deploy.json"
    deploy_cfg = json.loads(deploy_json_path.read_text(encoding="utf-8")) if deploy_json_path.exists() else {}
    foundry_cfg = spec.get("foundry") or {}
    mcp_cfg = deploy_cfg.get("mcp") or {}

    resolved_rg = resource_group or mcp_cfg.get("resource_group") or deploy_cfg.get("resource_group") or ""
    resolved_kv = keyvault_url or deploy_cfg.get("keyvault_url") or foundry_cfg.get("keyvault_url") or ""
    resolved_endpoint = endpoint or deploy_cfg.get("endpoint") or foundry_cfg.get("endpoint") or ""

    policy_path = path.parent / (spec.get("policy_file") or "policy.json")
    policy_data = json.loads(policy_path.read_text(encoding="utf-8")) if policy_path.exists() else DEFAULT_POLICY

    bundle_dir = generate_dedicated_mcp_bundle(
        path.parent / "deployments" / "mcp_server",
        spec=spec,
        policy_data=policy_data,
    )

    if dry_run or not resolved_rg:
        return {
            "deployed": False,
            "dry_run": dry_run,
            "bundle_dir": str(bundle_dir),
            "container_app_name": f"{spec.get('name', 'agent')}-mcp",
            "mcp_server_url": mcp_cfg.get("server_url") or "",
            "resource_group": resolved_rg,
        }

    mcp_dep = deploy_dedicated_mcp_container_app(
        bundle_dir,
        agent_name=spec.get("name", "agentfrontier"),
        resource_group=resolved_rg,
        acr_name=acr_name or mcp_cfg.get("acr_name"),
        containerapp_env=containerapp_env or mcp_cfg.get("containerapp_env"),
        containerapp_env_rg=containerapp_env_rg or mcp_cfg.get("containerapp_env_rg"),
        environment=environment,
        keyvault_url=resolved_kv or None,
        foundry_endpoint=resolved_endpoint or None,
        foundry_model=(spec.get("llm") or {}).get("model") or "gpt-4.1-mini",
    )

    spec.setdefault("foundry", {})["mcp_server_url"] = mcp_dep.get("mcp_server_url", "")
    if mcp_dep.get("mcp_project_connection_id"):
        spec["foundry"]["mcp_project_connection_id"] = mcp_dep["mcp_project_connection_id"]
    save_agent_spec(path, spec)
    if deploy_json_path.exists():
        deploy_cfg.setdefault("mcp", {})
        deploy_cfg["mcp"]["server_url"] = mcp_dep.get("mcp_server_url", "")
        if mcp_dep.get("mcp_project_connection_id"):
            deploy_cfg["mcp"]["project_connection_id"] = mcp_dep["mcp_project_connection_id"]
        deploy_cfg["mcp"]["resource_group"] = resolved_rg
        deploy_cfg["mcp"]["container_app_name"] = mcp_dep.get("container_app_name", "")
        deploy_json_path.write_text(json.dumps(deploy_cfg, indent=2), encoding="utf-8")

    return {"deployed": True, **mcp_dep}


def deploy_from_spec(
    spec_or_dir: str | Path,
    *,
    platform: str | None = None,
    environment: str = "dev",
    endpoint: str | None = None,
    api_key: str | None = None,
    mcp_url: str | None = None,
    mcp_connection_id: str | None = None,
    keyvault_url: str | None = None,
    azure_resource_group: str | None = None,
    acr_name: str | None = None,
    containerapp_env: str | None = None,
    containerapp_env_rg: str | None = None,
    auto_mcp: bool = True,
    dry_run: bool = False,
    gcp_project: str | None = None,
    location: str | None = None,
    progress_fn: Any = None,
) -> DeploymentResult:
    from .mcp_deploy import deploy_dedicated_mcp_cloud_run, deploy_dedicated_mcp_container_app, generate_dedicated_mcp_bundle

    def log(msg: str) -> None:
        if progress_fn is not None:
            progress_fn(msg)

    path, spec = load_agent_spec(spec_or_dir)
    deploy_json_path = path.parent / "deploy.json"
    config_json_path = path.parent / "config.json"

    deploy_cfg = json.loads(deploy_json_path.read_text(encoding="utf-8")) if deploy_json_path.exists() else {}
    file_cfg = json.loads(config_json_path.read_text(encoding="utf-8")) if config_json_path.exists() else {}

    if platform:
        spec["platform"] = platform
        save_agent_spec(path, spec)
    if file_cfg.get("data_sources") and not spec.get("data_sources"):
        spec["data_sources"] = file_cfg["data_sources"]
        save_agent_spec(path, spec)

    foundry_cfg = spec.get("foundry") or {}
    mcp_cfg = deploy_cfg.get("mcp") or {}

    resolved_platform = platform or deploy_cfg.get("platform") or spec.get("platform") or AgentPlatform.MICROSOFT_FOUNDRY
    resolved_project = deploy_cfg.get("project_name") or foundry_cfg.get("project_name") or spec.get("name", "agentfrontier-project")
    resolved_endpoint = endpoint or deploy_cfg.get("endpoint") or foundry_cfg.get("endpoint") or None
    resolved_mcp = mcp_url or mcp_cfg.get("server_url") or foundry_cfg.get("mcp_server_url") or None
    resolved_conn_id = mcp_connection_id or mcp_cfg.get("project_connection_id") or foundry_cfg.get("mcp_project_connection_id") or None
    resolved_kv = keyvault_url or deploy_cfg.get("keyvault_url") or file_cfg.get("keyvault_url") or foundry_cfg.get("keyvault_url") or None
    resolved_env = environment or deploy_cfg.get("environment") or "dev"
    resolved_rg = azure_resource_group or mcp_cfg.get("resource_group") or deploy_cfg.get("resource_group") or None

    dedicated_mcp_info: dict[str, Any] = {}
    if auto_mcp and (spec.get("data_sources") or []):
        log("  -> Generating 1-to-1 AgentFrontier MCP server bundle & governance policy...")
        policy_path = path.parent / (spec.get("policy_file") or "policy.json")
        policy_data = json.loads(policy_path.read_text(encoding="utf-8")) if policy_path.exists() else DEFAULT_POLICY
        bundle_dir = generate_dedicated_mcp_bundle(
            path.parent / "deployments" / "mcp_server",
            spec=spec,
            policy_data=policy_data,
        )
        dedicated_mcp_info["bundle_dir"] = str(bundle_dir)
        dedicated_mcp_info["relation"] = "1-to-1"
        dedicated_mcp_info["data_sources"] = [ds.get("id") for ds in spec.get("data_sources", [])]

        if (
            not resolved_mcp
            and not dry_run
            and resolved_platform == AgentPlatform.MICROSOFT_FOUNDRY
            and resolved_endpoint
            and resolved_rg
        ):
            mcp_dep = deploy_dedicated_mcp_container_app(
                bundle_dir,
                agent_name=spec.get("name", "agentfrontier"),
                resource_group=resolved_rg,
                acr_name=acr_name or mcp_cfg.get("acr_name"),
                containerapp_env=containerapp_env or mcp_cfg.get("containerapp_env"),
                containerapp_env_rg=containerapp_env_rg or mcp_cfg.get("containerapp_env_rg"),
                environment=resolved_env,
                keyvault_url=resolved_kv,
                foundry_endpoint=resolved_endpoint,
                foundry_model=(spec.get("llm") or {}).get("model") or "gpt-4.1-mini",
            )
            resolved_mcp = mcp_dep.get("mcp_server_url") or resolved_mcp
            resolved_conn_id = mcp_dep.get("mcp_project_connection_id") or resolved_conn_id
            dedicated_mcp_info.update(mcp_dep)
        elif (
            not resolved_mcp
            and not dry_run
            and AgentPlatform.normalize(resolved_platform) == AgentPlatform.GOOGLE_ADK
            and (gcp_project or deploy_cfg.get("gcp_project"))
        ):
            eff_gcp_proj = str(gcp_project or deploy_cfg.get("gcp_project"))
            eff_gcp_loc = str(location or deploy_cfg.get("location") or "us-central1")
            log(f"  -> Deploying 1-to-1 AgentFrontier MCP Server to Google Cloud Run ({eff_gcp_proj}/{eff_gcp_loc})...")
            try:
                gcp_mcp = deploy_dedicated_mcp_cloud_run(
                    bundle_dir,
                    agent_name=spec.get("name", "agentfrontier"),
                    gcp_project=eff_gcp_proj,
                    location=eff_gcp_loc,
                    environment=resolved_env,
                    keyvault_url=resolved_kv,
                    llm_model=(spec.get("llm") or {}).get("model") or "gemini-2.5-flash",
                )
                resolved_mcp = gcp_mcp.get("mcp_server_url") or resolved_mcp
                dedicated_mcp_info.update(gcp_mcp)
            except Exception as exc:
                log(f"  -> Cloud Run MCP deploy skipped/warning: {exc}")
                dedicated_mcp_info["cloud_run_warning"] = str(exc)

    log("  -> Building metadata Knowledge Graph & initializing AgentFrontier runtime...")
    af, target = build_from_spec(path)

    mcp_auth = (
        MCPAuthConfig(
            mode=MCPAuthMode.MULTI if resolved_conn_id else MCPAuthMode.ENTRA_ID,
            environment=resolved_env,
        )
        if resolved_mcp
        else None
    )

    cfg = DeploymentConfig(
        platform=resolved_platform,
        project_name=resolved_project,
        environment=resolved_env,
        endpoint=resolved_endpoint,
        api_key=api_key,
        output_dir=path.parent / "deployments",
        dry_run=dry_run,
        mcp_server_url=resolved_mcp,
        mcp_project_connection_id=resolved_conn_id,
        mcp_auth=mcp_auth,
        keyvault_url=resolved_kv,
        extra={
            "agent_auth": file_cfg.get("agent_auth") or deploy_cfg.get("agent_auth") or spec.get("agent_auth"),
            "config_file": str(config_json_path) if config_json_path.exists() else None,
            "deploy_file": str(deploy_json_path) if deploy_json_path.exists() else None,
            "gcp_project": gcp_project or deploy_cfg.get("gcp_project") or resolved_project,
            "location": location or deploy_cfg.get("location") or "us-central1",
        },
    )
    log(f"  -> Deploying agent to '{resolved_platform}' ({'dry-run' if dry_run else 'remote'})...")
    result = af.deploy(target, cfg)
    portal_url = result.metadata.get("portal_url") or _portal_url_for_platform(
        resolved_platform,
        gcp_project or deploy_cfg.get("gcp_project") or resolved_project,
        result.endpoint or resolved_endpoint,
    )
    result.metadata["portal_url"] = portal_url
    if dedicated_mcp_info:
        dedicated_mcp_info["mcp_server_url"] = resolved_mcp or ""
        result.metadata["dedicated_mcp"] = dedicated_mcp_info
    if deploy_json_path.exists():
        if resolved_endpoint:
            deploy_cfg["endpoint"] = resolved_endpoint
        if dedicated_mcp_info:
            deploy_cfg.setdefault("mcp", {})
            if resolved_mcp:
                deploy_cfg["mcp"]["server_url"] = resolved_mcp
            if resolved_rg:
                deploy_cfg["mcp"]["resource_group"] = resolved_rg
            if dedicated_mcp_info.get("container_app_name"):
                deploy_cfg["mcp"]["container_app_name"] = dedicated_mcp_info["container_app_name"]
        deploy_json_path.write_text(json.dumps(deploy_cfg, indent=2), encoding="utf-8")
    dep_out_dir = path.parent / "deployments"
    dep_out_dir.mkdir(parents=True, exist_ok=True)
    dep_res_payload = result.to_dict()
    dep_res_payload["portal_url"] = portal_url
    (dep_out_dir / "deployment_result.json").write_text(json.dumps(dep_res_payload, indent=2), encoding="utf-8")
    return result


def uninstall_agent_project(
    spec_or_dir: str | Path,
    *,
    endpoint: str | None = None,
    api_key: str | None = None,
    resource_group: str | None = None,
    container_app_name: str | None = None,
    delete_local: bool = False,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Uninstall an agent from Microsoft Foundry and delete its dedicated 1-to-1 MCP Container App."""
    import shutil
    from .deploy import delete_foundry_agent
    from .mcp_deploy import delete_dedicated_mcp_container_app

    path, spec = load_agent_spec(spec_or_dir)
    project_dir = path.parent
    deploy_json_path = project_dir / "deploy.json"
    deploy_cfg = json.loads(deploy_json_path.read_text(encoding="utf-8")) if deploy_json_path.exists() else {}

    foundry_cfg = spec.get("foundry") or {}
    mcp_cfg = deploy_cfg.get("mcp") or {}
    resolved_endpoint = endpoint or deploy_cfg.get("endpoint") or foundry_cfg.get("endpoint") or ""
    resolved_rg = resource_group or mcp_cfg.get("resource_group") or deploy_cfg.get("resource_group") or ""
    resolved_app = container_app_name or mcp_cfg.get("container_app_name") or None
    agent_names = [a.get("name") for a in (spec.get("agents") or []) if a.get("name")]
    if not agent_names and spec.get("name"):
        agent_names = [spec["name"]]

    foundry_results: list[dict[str, Any]] = []
    if resolved_endpoint and not dry_run:
        foundry_results = delete_foundry_agent(
            endpoint=resolved_endpoint,
            agent_names=agent_names,
            api_key=api_key,
        )
    elif resolved_endpoint and dry_run:
        foundry_results = [{"name": n, "dry_run": True, "deleted": False} for n in agent_names]

    container_app_result: dict[str, Any] = {}
    if resolved_rg and not dry_run:
        container_app_result = delete_dedicated_mcp_container_app(
            agent_name=spec.get("name", "agentfrontier"),
            resource_group=resolved_rg,
            container_app_name=resolved_app,
        )
    elif resolved_rg and dry_run:
        container_app_result = {
            "container_app_name": resolved_app or f"{spec.get('name', 'agent')}-mcp",
            "resource_group": resolved_rg,
            "dry_run": True,
            "deleted": False,
        }

    local_deleted = False
    if delete_local and not dry_run:
        shutil.rmtree(project_dir, ignore_errors=True)
        local_deleted = True

    return {
        "uninstalled": True,
        "agent_name": spec.get("name", ""),
        "directory": str(project_dir.resolve()),
        "foundry": foundry_results,
        "container_app": container_app_result,
        "local_deleted": local_deleted,
    }
