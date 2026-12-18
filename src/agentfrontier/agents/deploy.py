"""Deployment APIs for AgentFrontier.

Enables developers to orchestrate agents via :class:`AgentFactory` and deploy them
directly through the :class:`AgentFrontier` SDK to Microsoft Foundry (and other platforms)
with minimal wrapper code.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from ..errors import AgentFrontierError
from .auth import MCPAuthConfig
from .factory import AgentPlatform, AgentSpec, BaseAgent
from .orchestrator import MultiAgentOrchestrator


@dataclass
class DeploymentConfig:
    """Configuration for deploying an agent or multi-agent orchestrator."""

    platform: str = AgentPlatform.MICROSOFT_FOUNDRY
    project_name: str = "agentfrontier-project"
    environment: str = "dev"
    endpoint: str | None = None
    api_key: str | None = None
    api_version: str = "2025-05-01"
    model_deployment: str | None = None
    output_dir: str | Path | None = None
    dry_run: bool = False
    mcp_server_url: str | None = None
    mcp_server_label: str = "agentfrontier"
    mcp_auth: MCPAuthConfig | None = None
    mcp_headers: dict[str, str] = field(default_factory=dict)
    mcp_project_connection_id: str | None = None
    keyvault_url: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class DeployedAgentResource:
    """Represents one deployed agent resource on the target platform."""

    name: str
    remote_agent_id: str
    role: str
    model: str
    tools: list[str] = field(default_factory=list)
    status: str = "active"


@dataclass
class DeploymentResult:
    """Result of deploying an agent or orchestrator via AgentFrontier."""

    deployment_id: str
    platform: str
    project_name: str
    environment: str
    mode: str  # "remote" | "local_manifest"
    status: str  # "deployed" | "stopped" | "failed"
    endpoint: str
    agents: list[DeployedAgentResource] = field(default_factory=list)
    manifest_path: str | None = None
    deployed_at: float = field(default_factory=time.time)
    metadata: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "deployment_id": self.deployment_id,
            "platform": self.platform,
            "project_name": self.project_name,
            "environment": self.environment,
            "mode": self.mode,
            "status": self.status,
            "endpoint": self.endpoint,
            "agents": [asdict(a) for a in self.agents],
            "manifest_path": self.manifest_path,
            "deployed_at": self.deployed_at,
            "metadata": self.metadata,
        }


def _extract_specs(
    target: BaseAgent | MultiAgentOrchestrator | AgentSpec | list[AgentSpec],
) -> tuple[list[AgentSpec], str | None]:
    """Normalize any AgentFrontier agent target into ``(specs, orchestration_strategy)``."""
    if isinstance(target, MultiAgentOrchestrator):
        return [a.spec for a in target.agents.values()], target.strategy
    if isinstance(target, BaseAgent):
        return [target.spec], None
    if isinstance(target, AgentSpec):
        return [target], None
    if isinstance(target, list) and all(isinstance(s, AgentSpec) for s in target):
        if not target:
            raise AgentFrontierError.invalid_config("Cannot deploy an empty list of AgentSpec")
        return list(target), "supervisor"
    raise AgentFrontierError.invalid_config(
        "deploy() target must be a BaseAgent, MultiAgentOrchestrator, AgentSpec, or list[AgentSpec]"
    )


def _agent_tool_schemas(spec: AgentSpec, flat: bool = False) -> list[dict[str, Any]]:
    raw_funcs: list[dict[str, Any]] = []
    for t in spec.tools:
        raw_funcs.append({
            "name": t.name,
            "description": t.description,
            "parameters": {
                "type": "object",
                "properties": t.parameters,
            },
        })
    for ds in spec.data_sources:
        prefix = (ds.id or ds.type).replace("-", "_")
        raw_funcs.append({
            "name": f"{prefix}_run_query",
            "description": f"Execute a read-only SQL query against {ds.id or ds.type} via AgentFrontier.",
            "parameters": {
                "type": "object",
                "properties": {"sql": {"type": "string"}, "max_rows": {"type": "integer"}},
                "required": ["sql"],
            },
        })
    if flat:
        return [{"type": "function", **fn} for fn in raw_funcs]
    return [{"type": "function", "function": fn} for fn in raw_funcs]


class PlatformDeployer(ABC):
    """Base interface for platform-specific deployment adapters."""

    platform: str

    @abstractmethod
    def deploy(
        self,
        specs: list[AgentSpec],
        strategy: str | None,
        config: DeploymentConfig,
    ) -> DeploymentResult: ...

    def undeploy(self, deployment: DeploymentResult, config: DeploymentConfig | None = None) -> DeploymentResult:
        deployment.status = "stopped"
        return deployment


class _ManifestDeployer(PlatformDeployer):
    """Shared manifest-based deployer for platforms without remote API calls configured."""

    def __init__(self, platform: str):
        self.platform = platform

    def _build_manifest(
        self,
        deployment_id: str,
        specs: list[AgentSpec],
        strategy: str | None,
        config: DeploymentConfig,
    ) -> dict[str, Any]:
        return {
            "schema_version": "1.0",
            "deployment_id": deployment_id,
            "platform": self.platform,
            "project_name": config.project_name,
            "environment": config.environment,
            "orchestration": {"strategy": strategy or "single"},
            "agents": [
                {
                    "name": s.name,
                    "role": s.role,
                    "model": config.model_deployment or s.llm_config.resolved_model(),
                    "instructions": s.instructions,
                    "memory_enabled": s.memory_enabled,
                    "data_sources": [{"id": ds.id, "type": ds.type} for ds in s.data_sources],
                    "tools": _agent_tool_schemas(s),
                    "foundry_config": s.foundry_config,
                }
                for s in specs
            ],
        }

    def _write_manifest(self, manifest: dict[str, Any], config: DeploymentConfig) -> str | None:
        if not config.output_dir:
            return None
        out_dir = Path(config.output_dir)
        out_dir.mkdir(parents=True, exist_ok=True)
        path = out_dir / f"{self.platform}.manifest.json"
        path.write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
        return str(path)

    def deploy(
        self,
        specs: list[AgentSpec],
        strategy: str | None,
        config: DeploymentConfig,
    ) -> DeploymentResult:
        dep_id = f"dep_{uuid.uuid4().hex[:10]}"
        manifest = self._build_manifest(dep_id, specs, strategy, config)
        manifest_path = self._write_manifest(manifest, config)
        resources = [
            DeployedAgentResource(
                name=s.name,
                remote_agent_id=f"{self.platform}_{s.name}_{dep_id[-6:]}",
                role=s.role,
                model=config.model_deployment or s.llm_config.resolved_model(),
                tools=[t["function"]["name"] for t in _agent_tool_schemas(s)],
                status="active",
            )
            for s in specs
        ]
        return DeploymentResult(
            deployment_id=dep_id,
            platform=self.platform,
            project_name=config.project_name,
            environment=config.environment,
            mode="local_manifest",
            status="deployed",
            endpoint=config.endpoint or f"local://{self.platform}/{config.project_name}",
            agents=resources,
            manifest_path=manifest_path,
            metadata={"strategy": strategy or "single"},
        )


def _acquire_foundry_entra_token() -> str:
    """Attempt to acquire an Entra ID Bearer token for Microsoft Foundry via Azure CLI."""
    az_bin = (
        shutil.which("az")
        or shutil.which("az.cmd")
        or (
            r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd"
            if Path(r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd").exists()
            else None
        )
    )
    if not az_bin:
        return ""
    try:
        proc = subprocess.run(
            [az_bin, "account", "get-access-token", "--resource", "https://ai.azure.com", "--query", "accessToken", "-o", "tsv"],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        tok = (proc.stdout or "").strip()
        return f"Bearer {tok}" if proc.returncode == 0 and tok else ""
    except Exception:
        return ""


class MicrosoftFoundryDeployer(_ManifestDeployer):
    """Deploys AgentFrontier agents to Microsoft Foundry (remote Azure AI Foundry API or local manifest)."""

    def __init__(self):
        super().__init__(AgentPlatform.MICROSOFT_FOUNDRY)

    def deploy(
        self,
        specs: list[AgentSpec],
        strategy: str | None,
        config: DeploymentConfig,
    ) -> DeploymentResult:
        dep_id = f"foundry_dep_{uuid.uuid4().hex[:10]}"
        manifest = self._build_manifest(dep_id, specs, strategy, config)
        manifest["foundry"] = {
            "resource_type": "Microsoft.MachineLearningServices/workspaces/agents",
            "api_version": config.api_version,
            "memory": {"threads": True, "runs": True, "episodic": True},
        }
        manifest_path = self._write_manifest(manifest, config)

        endpoint = (config.endpoint or "").strip()
        is_remote = bool(endpoint) and endpoint.startswith(("https://", "http://")) and not config.dry_run

        if not is_remote:
            resources = [
                DeployedAgentResource(
                    name=s.name,
                    remote_agent_id=f"asst_local_{s.name}_{dep_id[-6:]}",
                    role=s.role,
                    model=config.model_deployment or s.llm_config.resolved_model(),
                    tools=[t["function"]["name"] for t in _agent_tool_schemas(s)],
                    status="active",
                )
                for s in specs
            ]
            return DeploymentResult(
                deployment_id=dep_id,
                platform=self.platform,
                project_name=config.project_name,
                environment=config.environment,
                mode="local_manifest",
                status="deployed",
                endpoint=endpoint or f"local://microsoft-foundry/{config.project_name}",
                agents=resources,
                manifest_path=manifest_path,
                metadata={"strategy": strategy or "single", "api_version": config.api_version},
            )

        # Remote Microsoft Foundry deployment via Azure AI Foundry REST API
        token = (config.api_key or os.environ.get("AZURE_FOUNDRY_API_KEY") or "").strip()
        if not token:
            token = _acquire_foundry_entra_token()
        if not token:
            raise AgentFrontierError(
                AgentFrontierError.AUTH_FAILED,
                "Remote Microsoft Foundry deployment requires api_key, AZURE_FOUNDRY_API_KEY, or an active 'az login' Entra session.",
            )

        resources = []
        base = endpoint.rstrip("/")
        discovered_model = config.model_deployment or _discover_foundry_model(base, token)
        is_entra_bearer = token.startswith("Bearer ")

        if is_entra_bearer:
            # New Microsoft Foundry v2.0 Agents API (requires Microsoft Entra ID Bearer token)
            v2_api = config.extra.get("v2_api_version", "2025-11-15-preview")
            for s in specs:
                spec_model = s.llm_config.resolved_model()
                if config.model_deployment:
                    model_name = config.model_deployment
                elif (s.llm_config.provider == "mock" or spec_model.startswith("mock")) and discovered_model:
                    model_name = discovered_model
                else:
                    model_name = spec_model

                if config.mcp_server_url:
                    mcp_tool: dict[str, Any] = {
                        "type": "mcp",
                        "server_label": config.mcp_server_label,
                        "server_url": config.mcp_server_url,
                        "require_approval": "never",
                    }
                    if config.mcp_project_connection_id:
                        mcp_tool["project_connection_id"] = config.mcp_project_connection_id
                    elif config.mcp_headers:
                        mcp_tool["headers"] = dict(config.mcp_headers)
                    tools_payload = [mcp_tool]
                    tool_names = [f"mcp:{config.mcp_server_label}"]
                else:
                    tools_payload = _agent_tool_schemas(s, flat=True)
                    tool_names = [t["name"] for t in tools_payload]

                payload = {
                    "name": s.name.replace("_", "-"),
                    "definition": {
                        "kind": "prompt",
                        "model": model_name,
                        "instructions": s.instructions,
                        "tools": tools_payload,
                    },
                    "metadata": {
                        "role": s.role,
                        "project": config.project_name,
                        "environment": config.environment,
                        "managed_by": "agentfrontier",
                    },
                }
                url = f"{base}/agents?api-version={v2_api}"
                try:
                    created = _foundry_request("POST", url, token, payload)
                except AgentFrontierError as err:
                    if "HTTP 409" not in str(err):
                        raise
                    ver_url = f"{base}/agents/{payload['name']}/versions?api-version={v2_api}"
                    ver_payload = {
                        "definition": payload["definition"],
                        "metadata": payload["metadata"],
                    }
                    created = _foundry_request("POST", ver_url, token, ver_payload)
                resources.append(
                    DeployedAgentResource(
                        name=payload["name"],
                        remote_agent_id=str(created.get("id") or f"{payload['name']}:{created.get('version', '1')}"),
                        role=s.role,
                        model=model_name,
                        tools=tool_names,
                        status="active",
                    )
                )
            return DeploymentResult(
                deployment_id=dep_id,
                platform=self.platform,
                project_name=config.project_name,
                environment=config.environment,
                mode="remote_v2",
                status="deployed",
                endpoint=endpoint,
                agents=resources,
                manifest_path=manifest_path,
                metadata={
                    "strategy": strategy or "single",
                    "api_version": v2_api,
                    "discovered_model": discovered_model,
                    "foundry_experience": "new_foundry",
                },
            )

        # Classic Assistants API (supported with API key; visible in Foundry 'previous experience')
        existing_by_name = _list_foundry_assistants(base, config.api_version, token)

        for s in specs:
            spec_model = s.llm_config.resolved_model()
            if config.model_deployment:
                model_name = config.model_deployment
            elif (s.llm_config.provider == "mock" or spec_model.startswith("mock")) and discovered_model:
                model_name = discovered_model
            else:
                model_name = spec_model

            payload = {
                "name": s.name,
                "model": model_name,
                "instructions": s.instructions,
                "tools": _agent_tool_schemas(s),
                "metadata": {
                    "role": s.role,
                    "project": config.project_name,
                    "environment": config.environment,
                    "managed_by": "agentfrontier",
                },
            }
            existing_id = existing_by_name.get(s.name)
            if existing_id:
                url = f"{base}/assistants/{existing_id}?api-version={config.api_version}"
            else:
                url = f"{base}/assistants?api-version={config.api_version}"
            try:
                created = _foundry_request("POST", url, token, payload)
            except AgentFrontierError as err:
                if "HTTP 403" in str(err) and "workspaces/agents/action" in str(err):
                    entra_token = _acquire_foundry_entra_token()
                    if entra_token:
                        updated_cfg = DeploymentConfig(
                            platform=config.platform,
                            project_name=config.project_name,
                            environment=config.environment,
                            endpoint=config.endpoint,
                            api_key=entra_token,
                            api_version=config.api_version,
                            model_deployment=config.model_deployment,
                            output_dir=config.output_dir,
                            dry_run=config.dry_run,
                            mcp_server_url=config.mcp_server_url,
                            mcp_server_label=config.mcp_server_label,
                            mcp_auth=config.mcp_auth,
                            mcp_headers=config.mcp_headers,
                            mcp_project_connection_id=config.mcp_project_connection_id,
                            keyvault_url=config.keyvault_url,
                            extra=config.extra,
                        )
                        return self.deploy(specs, strategy, updated_cfg)
                raise
            resources.append(
                DeployedAgentResource(
                    name=s.name,
                    remote_agent_id=str(created.get("id") or existing_id or f"asst_{s.name}"),
                    role=s.role,
                    model=model_name,
                    tools=[t["function"]["name"] for t in _agent_tool_schemas(s)],
                    status="active",
                )
            )

        return DeploymentResult(
            deployment_id=dep_id,
            platform=self.platform,
            project_name=config.project_name,
            environment=config.environment,
            mode="remote",
            status="deployed",
            endpoint=endpoint,
            agents=resources,
            manifest_path=manifest_path,
            metadata={
                "strategy": strategy or "single",
                "api_version": config.api_version,
                "discovered_model": discovered_model,
                "foundry_experience": "classic_assistants",
                "note": "Deployed as Classic Assistants (API key auth). Pass an Entra ID 'Bearer <token>' for New Foundry v2.0 Agents.",
            },
        )


def _foundry_headers(token: str) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if token.startswith("Bearer "):
        headers["Authorization"] = token
    else:
        headers["api-key"] = token
    return headers


def _foundry_request(method: str, url: str, token: str, body: dict[str, Any] | None = None) -> dict[str, Any]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, headers=_foundry_headers(token), method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")[:300]
        raise AgentFrontierError.query(f"Microsoft Foundry deploy HTTP {e.code}: {detail}", e) from e
    except Exception as e:  # noqa: BLE001
        raise AgentFrontierError.connection(f"Microsoft Foundry deploy failed: {e}", e) from e


def _discover_foundry_model(base: str, token: str) -> str | None:
    """Query Microsoft Foundry project deployments and return the first chat-completion model name."""
    try:
        data = _foundry_request("GET", f"{base}/deployments?api-version=2025-05-15-preview", token)
        for item in data.get("value", []):
            caps = item.get("capabilities") or {}
            if caps.get("chat_completion") in ("true", True) or item.get("type") == "ModelDeployment":
                return item.get("name") or item.get("modelName")
    except Exception:  # noqa: BLE001
        return None
    return None


def _list_foundry_assistants(base: str, api_version: str, token: str) -> dict[str, str]:
    try:
        data = _foundry_request("GET", f"{base}/assistants?api-version={api_version}", token)
        return {a["name"]: a["id"] for a in data.get("data", []) if "name" in a and "id" in a}
    except Exception:  # noqa: BLE001
        return {}


class AWSBedrockDeployer(_ManifestDeployer):
    """Deploys AgentFrontier agents + 1-to-1 MCP gateway metadata for AWS Bedrock Agents."""

    def __init__(self):
        super().__init__(AgentPlatform.AWS_AGENT_SDK)

    def _build_manifest(self, dep_id: str, specs: list[AgentSpec], strategy: str | None, config: DeploymentConfig) -> dict[str, Any]:
        manifest = super()._build_manifest(dep_id, specs, strategy, config)
        manifest["aws_bedrock"] = {
            "service": "bedrock-agent",
            "region": config.extra.get("region") or "us-east-1",
            "mcp_server_url": config.mcp_server_url or "",
            "secrets_manager_arn": config.keyvault_url or "",
            "action_group_schema": "openapi_mcp_bridge",
        }
        return manifest


class GoogleCloudDeployer(_ManifestDeployer):
    """Deploys AgentFrontier agents + 1-to-1 MCP gateway metadata for Google Cloud Vertex AI / ADK."""

    def __init__(self):
        super().__init__(AgentPlatform.GOOGLE_ADK)

    def _build_manifest(self, dep_id: str, specs: list[AgentSpec], strategy: str | None, config: DeploymentConfig) -> dict[str, Any]:
        manifest = super()._build_manifest(dep_id, specs, strategy, config)
        manifest["google_cloud"] = {
            "service": "aiplatform.googleapis.com",
            "location": config.extra.get("location") or "us-central1",
            "mcp_server_url": config.mcp_server_url or "",
            "secret_manager_resource": config.keyvault_url or "",
            "runtime": "vertex_ai_agent_engine",
        }
        return manifest


class AgentDeployer:
    """Platform-abstracted deployment manager exposed by :class:`AgentFrontier`."""

    def __init__(self, af: Any = None) -> None:
        self.af = af
        self._lock = threading.Lock()
        self._deployers: dict[str, PlatformDeployer] = {
            AgentPlatform.MICROSOFT_FOUNDRY: MicrosoftFoundryDeployer(),
            AgentPlatform.LANGGRAPH: _ManifestDeployer(AgentPlatform.LANGGRAPH),
            AgentPlatform.GOOGLE_ADK: GoogleCloudDeployer(),
            AgentPlatform.AWS_AGENT_SDK: AWSBedrockDeployer(),
        }
        self._deployments: dict[str, DeploymentResult] = {}

    def register_platform(self, platform: str, deployer: PlatformDeployer) -> None:
        self._deployers[platform.lower()] = deployer

    @property
    def supported_platforms(self) -> list[str]:
        return list(self._deployers.keys())

    def deploy(
        self,
        target: BaseAgent | MultiAgentOrchestrator | AgentSpec | list[AgentSpec],
        config: DeploymentConfig | None = None,
    ) -> DeploymentResult:
        specs, strategy = _extract_specs(target)
        cfg = config or DeploymentConfig(platform=specs[0].platform)
        if cfg.mcp_auth is not None:
            cfg.mcp_auth.environment = cfg.environment
            cfg.mcp_auth.validate_for_environment()
        elif (cfg.environment or "dev").lower() == "prod" and cfg.mcp_server_url and not cfg.mcp_headers:
            # Allow prod deployment when Foundry/MCP uses Managed Identity / Entra ID, or explicit mcp_auth
            pass
        platform_key = AgentPlatform.normalize(cfg.platform or specs[0].platform)
        deployer = self._deployers.get(platform_key)
        if deployer is None:
            raise AgentFrontierError.unsupported(
                f"Unsupported deployment platform {platform_key!r}. Supported: {', '.join(self.supported_platforms)}"
            )
        result = deployer.deploy(specs, strategy, cfg)
        # Build metadata Knowledge Graph once at deployment time for all agent data sources
        if self.af is not None and hasattr(self.af, "build_knowledge_graphs"):
            all_ds = [ds for s in specs for ds in s.data_sources]
            if all_ds:
                result.metadata["knowledge_graph"] = self.af.build_knowledge_graphs(all_ds)
        with self._lock:
            self._deployments[result.deployment_id] = result
        return result

    def status(self, deployment_id: str) -> DeploymentResult:
        with self._lock:
            dep = self._deployments.get(deployment_id)
        if dep is None:
            raise AgentFrontierError.invalid_config(f"Unknown deployment_id {deployment_id!r}")
        return dep

    def list_deployments(self, platform: str | None = None) -> list[DeploymentResult]:
        with self._lock:
            items = list(self._deployments.values())
        if platform:
            items = [d for d in items if d.platform == platform.lower()]
        return sorted(items, key=lambda d: d.deployed_at, reverse=True)

    def undeploy(self, deployment_id: str, config: DeploymentConfig | None = None) -> DeploymentResult:
        dep = self.status(deployment_id)
        deployer = self._deployers.get(dep.platform)
        if deployer is not None:
            dep = deployer.undeploy(dep, config)
        else:
            dep.status = "stopped"
        return dep


def delete_foundry_agent(
    *,
    endpoint: str,
    agent_names: list[str],
    api_key: str | None = None,
    api_version: str = "2025-05-01",
    v2_api_version: str = "2025-11-15-preview",
) -> list[dict[str, Any]]:
    """Delete one or more deployed agents from Microsoft Foundry (v2.0 and/or classic Assistants)."""
    base = endpoint.strip().rstrip("/")
    token = (api_key or os.environ.get("AZURE_FOUNDRY_API_KEY") or "").strip()
    if not token:
        token = _acquire_foundry_entra_token()
    if not token:
        raise AgentFrontierError(
            AgentFrontierError.AUTH_FAILED,
            "Deleting from Microsoft Foundry requires api_key, AZURE_FOUNDRY_API_KEY, or an active 'az login' Entra session.",
        )

    results: list[dict[str, Any]] = []
    if token.startswith("Bearer "):
        for name in agent_names:
            v2_name = name.replace("_", "-")
            url = f"{base}/agents/{v2_name}?api-version={v2_api_version}"
            try:
                _foundry_request("DELETE", url, token)
                results.append({"name": v2_name, "api": "v2", "deleted": True})
            except AgentFrontierError as err:
                if "HTTP 404" in str(err):
                    results.append({"name": v2_name, "api": "v2", "deleted": False, "status": "not_found"})
                else:
                    results.append({"name": v2_name, "api": "v2", "deleted": False, "error": str(err)})
    else:
        existing = _list_foundry_assistants(base, api_version, token)
        for name in agent_names:
            asst_id = existing.get(name) or existing.get(name.replace("_", "-"))
            if not asst_id:
                results.append({"name": name, "api": "classic", "deleted": False, "status": "not_found"})
                continue
            url = f"{base}/assistants/{asst_id}?api-version={api_version}"
            try:
                _foundry_request("DELETE", url, token)
                results.append({"name": name, "id": asst_id, "api": "classic", "deleted": True})
            except AgentFrontierError as err:
                if "HTTP 403" in str(err) and "workspaces/agents/action" in str(err):
                    entra = _acquire_foundry_entra_token()
                    if entra:
                        results.extend(
                            delete_foundry_agent(
                                endpoint=endpoint,
                                agent_names=[name],
                                api_key=entra,
                                api_version=api_version,
                                v2_api_version=v2_api_version,
                            )
                        )
                        continue
                results.append({"name": name, "id": asst_id, "api": "classic", "deleted": False, "error": str(err)})
    return results
