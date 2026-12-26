"""Dedicated 1-to-1 AgentFrontier MCP Server bundler and Azure Container Apps deployer.

Every agent orchestration with configured data sources can bundle and deploy its
own dedicated ``<agent-name>-mcp`` container app so all data sources, Key Vault
secret resolution, knowledge graphs, semantic cache, and governance policies sit
behind that agent's 1-to-1 AgentFrontier MCP instance.
"""

from __future__ import annotations

import base64
import json
import os
import re
import secrets
import shutil
import subprocess
import tarfile
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .auth import MCPAuthMode

_MCP_MAIN_PY = '''"""Dedicated 1-to-1 AgentFrontier MCP Server."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path

from agentfrontier import (
    AgentFrontier,
    AzureKeyVaultSecretResolver,
    ConnectionConfig,
    FoundryMemoryManager,
    LLMConfig,
    MCPAuthConfig,
    MCPAuthMode,
    SQLiteMemoryStore,
)
from agentfrontier.agents import FoundryCacheStore, create_mcp_fastapi_app
from agentfrontier.cache import SemanticCache
from agentfrontier.governance import Governance, RuleClassifier, RulePDP
from agentfrontier.secrets import Secrets

HERE = Path(__file__).resolve().parent
SPEC = json.loads((HERE / "agent.spec.json").read_text(encoding="utf-8"))
POLICY_PATH = HERE / "policy.json"

foundry_cfg = SPEC.get("foundry") or {}
keyvault_url = os.environ.get("AZURE_KEYVAULT_URL") or foundry_cfg.get("keyvault_url") or ""
resolvers = [AzureKeyVaultSecretResolver(keyvault_url, use_managed_identity=True)] if keyvault_url else []

governance = Governance(
    RulePDP.from_file(POLICY_PATH),
    subject=f"{SPEC.get('name', 'agent')}-mcp",
    purpose=SPEC.get("template", "analytics"),
    classifier=RuleClassifier.builtin(),
)
foundry_memory = FoundryMemoryManager(SQLiteMemoryStore("/tmp/foundry_cache.db"))
semantic_cache = SemanticCache(FoundryCacheStore(foundry_memory), default_ttl_s=3600)

llm_spec = SPEC.get("llm") or {}
foundry_endpoint = os.environ.get("FOUNDRY_ENDPOINT") or foundry_cfg.get("endpoint") or ""
foundry_model = os.environ.get("FOUNDRY_MODEL") or llm_spec.get("model") or "gpt-4.1-mini"
foundry_key_ref = os.environ.get("FOUNDRY_API_KEY", "${akv:foundry-api-key}")
_secrets = Secrets(resolvers)
_foundry_key = None
try:
    _foundry_key = _secrets.resolve(foundry_key_ref)
except Exception:
    _foundry_key = os.environ.get("AZURE_FOUNDRY_API_KEY") or None

llm_config = (
    LLMConfig(provider="foundry", model=foundry_model, api_key=_foundry_key, base_url=foundry_endpoint)
    if _foundry_key and foundry_endpoint
    else LLMConfig(provider="mock")
)

af = AgentFrontier(
    secret_resolvers=resolvers,
    governance=governance,
    semantic_cache=semantic_cache,
    llm_config=llm_config,
)

connections = [ConnectionConfig.from_json(ds) for ds in (SPEC.get("data_sources") or [])]

mcp_env = os.environ.get("MCP_ENVIRONMENT", "dev")
mcp_auth_mode = os.environ.get("MCP_AUTH_MODE", MCPAuthMode.MULTI)
mcp_api_key_ref = os.environ.get("MCP_API_KEY", "${akv:mcp-api-key}")
_api_keys: list[str] = []
try:
    k = _secrets.resolve(mcp_api_key_ref)
    if k:
        _api_keys.append(k)
except Exception:
    pass

auth_cfg = MCPAuthConfig(
    mode=mcp_auth_mode,
    environment=mcp_env,
    tenant_id=os.environ.get("ENTRA_TENANT_ID"),
    audience=os.environ.get("ENTRA_AUDIENCE", "https://ai.azure.com"),
    api_keys=_api_keys,
)

app = create_mcp_fastapi_app(
    af,
    connections,
    auth_config=auth_cfg,
    server_name=f"{SPEC.get('name', 'agent')}-mcp",
    governance=governance,
    semantic_cache=semantic_cache,
)
'''

_MCP_DOCKERFILE = '''FROM python:3.11-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
EXPOSE 8000
CMD ["uvicorn", "main:app", "--host", "0.0.0.0", "--port", "8000"]
'''

_MCP_REQUIREMENTS = '''fastapi>=0.115.0
uvicorn>=0.30.0
psycopg[binary]>=3.1.0
PyJWT>=2.8.0
cryptography>=42.0.0
'''


def _sanitize_app_name(name: str) -> str:
    cleaned = re.sub(r"[^a-z0-9-]", "-", name.lower()).strip("-")
    cleaned = re.sub(r"-+", "-", cleaned) or "agentfrontier"
    suffix = "-mcp"
    return f"{cleaned[: 32 - len(suffix)]}{suffix}"


def _find_az() -> str | None:
    return (
        shutil.which("az")
        or shutil.which("az.cmd")
        or (
            r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd"
            if Path(r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd").exists()
            else None
        )
    )


def generate_dedicated_mcp_bundle(
    output_dir: str | Path,
    *,
    spec: dict[str, Any],
    policy_data: dict[str, Any] | None = None,
) -> Path:
    """Generate a self-contained 1-to-1 AgentFrontier MCP server bundle for an agent."""
    out = Path(output_dir)
    out.mkdir(parents=True, exist_ok=True)

    (out / "main.py").write_text(_MCP_MAIN_PY, encoding="utf-8")
    (out / "Dockerfile").write_text(_MCP_DOCKERFILE, encoding="utf-8")
    (out / "requirements.txt").write_text(_MCP_REQUIREMENTS, encoding="utf-8")
    (out / "agent.spec.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    (out / "policy.json").write_text(json.dumps(policy_data or {"rules": []}, indent=2), encoding="utf-8")

    # Copy local agentfrontier package so the container builds without PyPI access
    pkg_src = Path(__file__).resolve().parents[1]
    pkg_dst = out / "agentfrontier"
    if pkg_dst.exists():
        shutil.rmtree(pkg_dst)
    shutil.copytree(pkg_src, pkg_dst, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return out


def list_azure_containerapp_envs(az_bin: str, resource_group: str | None = None) -> list[dict[str, str]]:
    """List Azure Container Apps Managed Environments (in one RG or subscription-wide)."""
    cmd = [az_bin, "containerapp", "env", "list"]
    if resource_group:
        cmd.extend(["-g", resource_group])
    cmd.extend(["--query", "[].{name:name,rg:resourceGroup,id:id,location:location}", "-o", "json"])
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not (proc.stdout or "").strip():
        return []
    try:
        rows = json.loads(proc.stdout)
        return [r for r in rows if isinstance(r, dict) and r.get("name") and r.get("id")]
    except Exception:
        return []


def _resolve_containerapp_env(
    az_bin: str,
    resource_group: str,
    *,
    containerapp_env: str | None = None,
    containerapp_env_rg: str | None = None,
    default_name: str = "",
) -> dict[str, Any]:
    """Resolve an existing Container Apps Environment (same-RG, cross-RG, or full ARM ID)."""
    raw_env = (containerapp_env or "").strip()
    if raw_env.lower().startswith("/subscriptions/"):
        m = re.search(
            r"/resourceGroups/([^/]+)/providers/Microsoft\.App/managedEnvironments/([^/]+)",
            raw_env,
            re.IGNORECASE,
        )
        if not m:
            raise RuntimeError(f"Invalid Container Apps Environment ARM ID: {raw_env}")
        env_rg, env_name = m.group(1), m.group(2)
        meta_proc = subprocess.run(
            [az_bin, "containerapp", "env", "show", "-n", env_name, "-g", env_rg, "--query", "{id:id,location:location}", "-o", "json"],
            capture_output=True, text=True, check=True,
        )
        meta = json.loads(meta_proc.stdout)
        return {
            "name": env_name,
            "resource_group": env_rg,
            "id": meta["id"],
            "location": meta.get("location") or "eastus2",
            "pre_existing": True,
        }

    if raw_env:
        target_rg = (containerapp_env_rg or resource_group).strip()
        meta_proc = subprocess.run(
            [az_bin, "containerapp", "env", "show", "-n", raw_env, "-g", target_rg, "--query", "{id:id,location:location}", "-o", "json"],
            capture_output=True, text=True, check=False,
        )
        if meta_proc.returncode == 0 and (meta_proc.stdout or "").strip():
            meta = json.loads(meta_proc.stdout)
            return {
                "name": raw_env,
                "resource_group": target_rg,
                "id": meta["id"],
                "location": meta.get("location") or "eastus2",
                "pre_existing": True,
            }
        sub_envs = list_azure_containerapp_envs(az_bin)
        if not containerapp_env_rg:
            for item in sub_envs:
                if item.get("name") == raw_env:
                    return {
                        "name": item["name"],
                        "resource_group": item.get("rg") or target_rg,
                        "id": item["id"],
                        "location": item.get("location") or "eastus2",
                        "pre_existing": True,
                    }
        avail = ", ".join(f"{e['name']} (rg={e.get('rg')})" for e in sub_envs) or "none"
        raise RuntimeError(
            f"Container Apps Environment '{raw_env}' not found in resource group '{target_rg}'. "
            f"Available environments in subscription: {avail}."
        )

    rg_envs = list_azure_containerapp_envs(az_bin, resource_group=resource_group)
    if rg_envs:
        first = rg_envs[0]
        return {
            "name": first["name"],
            "resource_group": first.get("rg") or resource_group,
            "id": first["id"],
            "location": first.get("location") or "eastus2",
            "pre_existing": True,
        }

    sub_envs = list_azure_containerapp_envs(az_bin)
    if sub_envs:
        first = sub_envs[0]
        return {
            "name": first["name"],
            "resource_group": first.get("rg") or resource_group,
            "id": first["id"],
            "location": first.get("location") or "eastus2",
            "pre_existing": True,
        }

    return {
        "name": default_name,
        "resource_group": resource_group,
        "id": "",
        "location": "",
        "pre_existing": False,
    }


def _deploy_via_blob_bundle(
    az_bin: str,
    bundle: Path,
    *,
    app_name: str,
    resource_group: str,
    containerapp_env: str | None,
    containerapp_env_rg: str | None = None,
    env_args: list[str],
    keyvault_url: str | None,
) -> dict[str, Any]:
    """Fallback when ACR Tasks / local Docker are unavailable: deploy python:3.12-slim + Blob bundle."""
    # 1. Find storage account in resource_group
    sa_proc = subprocess.run(
        [az_bin, "storage", "account", "list", "-g", resource_group, "--query", "[0].name", "-o", "tsv"],
        capture_output=True, text=True, check=True,
    )
    sa_name = (sa_proc.stdout or "").strip()
    created_sa = ""
    if not sa_name:
        loc_proc = subprocess.run(
            [az_bin, "group", "show", "-n", resource_group, "--query", "location", "-o", "tsv"],
            capture_output=True, text=True,
        )
        sa_loc = (loc_proc.stdout or "").strip() or "eastus2"
        sa_name = f"afmcp{secrets.token_hex(6)}"[:24]
        subprocess.run(
            [
                az_bin, "storage", "account", "create",
                "--name", sa_name,
                "--resource-group", resource_group,
                "--location", sa_loc,
                "--sku", "Standard_LRS",
                "--kind", "StorageV2",
                "--allow-blob-public-access", "false",
            ],
            capture_output=True, text=True, check=True,
        )
        created_sa = sa_name
    if created_sa or (sa_name and sa_name.startswith("afmcp")):
        prov_meta_file = bundle.parent / ".af_provisioned.json"
        existing_meta = json.loads(prov_meta_file.read_text(encoding="utf-8")) if prov_meta_file.exists() else {}
        existing_meta["storage_account"] = created_sa or sa_name
        prov_meta_file.write_text(json.dumps(existing_meta, indent=2), encoding="utf-8")

    # 2. Package bundle as .tar.gz
    tgz_path = bundle.parent / f"{app_name}.tar.gz"
    with tarfile.open(tgz_path, "w:gz") as tf:
        for item in bundle.rglob("*"):
            tf.add(item, arcname=item.relative_to(bundle))

    # 3. Get storage key, ensure container, upload, generate SAS URL
    key_proc = subprocess.run(
        [az_bin, "storage", "account", "keys", "list", "-g", resource_group, "-n", sa_name, "--query", "[0].value", "-o", "tsv"],
        capture_output=True, text=True, check=True,
    )
    sa_key = (key_proc.stdout or "").strip()
    container = "mcp-bundles"
    blob_name = f"{app_name}.tar.gz"

    subprocess.run(
        [az_bin, "storage", "container", "create", "--name", container, "--account-name", sa_name, "--account-key", sa_key],
        capture_output=True, text=True, check=False,
    )
    subprocess.run(
        [
            az_bin, "storage", "blob", "upload",
            "--account-name", sa_name, "--account-key", sa_key,
            "--container-name", container, "--name", blob_name,
            "--file", str(tgz_path), "--overwrite",
        ],
        check=True,
    )
    expiry = (datetime.now(timezone.utc) + timedelta(days=365)).strftime("%Y-%m-%dT%H:%MZ")
    sas_proc = subprocess.run(
        [
            az_bin, "storage", "blob", "generate-sas",
            "--account-name", sa_name, "--account-key", sa_key,
            "--container-name", container, "--name", blob_name,
            "--permissions", "r", "--expiry", expiry, "-o", "tsv",
        ],
        capture_output=True, text=True, check=True,
    )
    sas_tok = (sas_proc.stdout or "").strip()
    bundle_url = f"https://{sa_name}.blob.core.windows.net/{container}/{blob_name}?{sas_tok}"
    bundle_url_b64 = base64.b64encode(bundle_url.encode("utf-8")).decode("ascii")

    # 4. Discover Container Apps environment ID & location (same-RG, cross-RG, or create if none)
    env_info = _resolve_containerapp_env(
        az_bin,
        resource_group,
        containerapp_env=containerapp_env,
        containerapp_env_rg=containerapp_env_rg,
        default_name=f"{app_name}-env",
    )
    env_id = env_info.get("id") or ""
    location = env_info.get("location") or "eastus2"
    if not env_id:
        loc_proc = subprocess.run(
            [az_bin, "group", "show", "-n", resource_group, "--query", "location", "-o", "tsv"],
            capture_output=True, text=True, check=False,
        )
        env_loc = (loc_proc.stdout or "").strip() or "eastus2"
        env_name = env_info["name"]
        create_proc = subprocess.run(
            [
                az_bin, "containerapp", "env", "create",
                "-n", env_name, "-g", resource_group, "--location", env_loc,
                "--query", "{id:id,location:location}", "-o", "json",
            ],
            capture_output=True, text=True, check=False,
        )
        if create_proc.returncode != 0:
            err_msg = f"{create_proc.stdout or ''}\n{create_proc.stderr or ''}".strip()
            if "MaxNumberOfGlobalEnvironmentsInSubExceeded" in err_msg:
                sub_envs = list_azure_containerapp_envs(az_bin)
                avail = ", ".join(f"{e['name']} (rg={e.get('rg')})" for e in sub_envs) or "none"
                raise RuntimeError(
                    f"Azure Managed Environment quota reached (MaxNumberOfGlobalEnvironmentsInSubExceeded). "
                    f"Pass an existing environment via --containerapp-env <name> --containerapp-env-rg <rg>. "
                    f"Available: {avail}"
                )
            raise subprocess.CalledProcessError(create_proc.returncode, create_proc.args, output=create_proc.stdout, stderr=create_proc.stderr)
        created_meta = json.loads(create_proc.stdout)
        env_id = created_meta["id"]
        location = created_meta.get("location") or env_loc
        env_info.update({"id": env_id, "location": location, "pre_existing": False})
        prov_meta_file = bundle.parent / ".af_provisioned.json"
        existing_meta = json.loads(prov_meta_file.read_text(encoding="utf-8")) if prov_meta_file.exists() else {}
        existing_meta["containerapp_envs"] = sorted(set(existing_meta.get("containerapp_envs", [])) | {env_name})
        prov_meta_file.write_text(json.dumps(existing_meta, indent=2), encoding="utf-8")
    elif env_info.get("pre_existing"):
        prov_meta_file = bundle.parent / ".af_provisioned.json"
        existing_meta = json.loads(prov_meta_file.read_text(encoding="utf-8")) if prov_meta_file.exists() else {}
        existing_meta["pre_existing_envs"] = sorted(set(existing_meta.get("pre_existing_envs", [])) | {env_info["name"]})
        prov_meta_file.write_text(json.dumps(existing_meta, indent=2), encoding="utf-8")

    startup_py = (
        "import base64,os,subprocess,tarfile,urllib.request;"
        "os.makedirs('/app',exist_ok=True);os.chdir('/app');"
        "u=base64.b64decode(os.environ['BUNDLE_URL_B64']).decode();"
        "urllib.request.urlretrieve(u,'b.tgz');"
        "tarfile.open('b.tgz').extractall('.');"
        "subprocess.check_call(['pip','install','--no-cache-dir','-r','requirements.txt']);"
        "os.execvp('uvicorn',['uvicorn','main:app','--host','0.0.0.0','--port','8000'])"
    )
    all_env = [f"BUNDLE_URL_B64={bundle_url_b64}", *env_args]
    env_objs = [{"name": k, "value": v} for k, v in (item.split("=", 1) for item in all_env)]

    arm_payload = {
        "location": location,
        "identity": {"type": "SystemAssigned"},
        "properties": {
            "managedEnvironmentId": env_id,
            "configuration": {
                "ingress": {"external": True, "targetPort": 8000},
            },
            "template": {
                "scale": {"minReplicas": 1, "maxReplicas": 1},
                "containers": [{
                    "name": app_name,
                    "image": "python:3.12-slim",
                    "resources": {"cpu": 0.5, "memory": "1.0Gi"},
                    "command": ["python", "-c", startup_py],
                    "env": env_objs,
                }],
            },
        },
    }
    arm_json_path = bundle.parent / f"{app_name}.arm.json"
    arm_json_path.write_text(json.dumps(arm_payload, indent=2), encoding="utf-8")

    sub_id = env_id.split("/subscriptions/")[1].split("/")[0]
    arm_url = (
        f"https://management.azure.com/subscriptions/{sub_id}/resourceGroups/{resource_group}"
        f"/providers/Microsoft.App/containerApps/{app_name}?api-version=2024-03-01"
    )
    subprocess.run(
        [az_bin, "rest", "--method", "PUT", "--url", arm_url, "--body", f"@{arm_json_path}"],
        capture_output=True, text=True, check=True,
    )
    import time as _time
    for _ in range(18):
        st_proc = subprocess.run(
            [
                az_bin, "containerapp", "show", "-n", app_name, "-g", resource_group,
                "--query", "{state:properties.provisioningState,fqdn:properties.configuration.ingress.fqdn}",
                "-o", "json",
            ],
            capture_output=True, text=True, check=False,
        )
        if st_proc.returncode == 0 and st_proc.stdout.strip():
            st = json.loads(st_proc.stdout)
            if st.get("fqdn") or st.get("state") in ("Succeeded", "Failed"):
                break
        _time.sleep(5)

    # 5. Grant Key Vault Secrets User to the Container App Managed Identity if keyvault_url is set
    if keyvault_url:
        kv_name = keyvault_url.replace("https://", "").split(".")[0].strip("/")
        mi_proc = subprocess.run(
            [az_bin, "containerapp", "show", "-n", app_name, "-g", resource_group, "--query", "identity.principalId", "-o", "tsv"],
            capture_output=True, text=True, check=False,
        )
        principal_id = (mi_proc.stdout or "").strip()
        kv_id_proc = subprocess.run(
            [az_bin, "keyvault", "show", "-n", kv_name, "--query", "id", "-o", "tsv"],
            capture_output=True, text=True, check=False,
        )
        kv_id = (kv_id_proc.stdout or "").strip()
        if principal_id and kv_id:
            subprocess.run(
                [
                    az_bin, "role", "assignment", "create",
                    "--assignee-object-id", principal_id,
                    "--assignee-principal-type", "ServicePrincipal",
                    "--role", "Key Vault Secrets User",
                    "--scope", kv_id,
                ],
                capture_output=True, text=True, check=False,
            )


    return env_info


def _ensure_foundry_mcp_connection(
    az_bin: str,
    *,
    app_name: str,
    resource_group: str,
    foundry_endpoint: str,
    mcp_server_url: str,
    keyvault_url: str | None,
) -> str:
    """Create or update a Foundry Project custom_MCP connection pointing at the dedicated MCP Container App."""
    if "/api/projects/" not in foundry_endpoint or not mcp_server_url:
        return ""
    host_part, rest = foundry_endpoint.split("/api/projects/", 1)
    account_name = host_part.replace("https://", "").replace("http://", "").split(".")[0]
    project_name = rest.strip("/").split("/")[0]
    if not account_name or not project_name:
        return ""

    # Prefer Entra ID ProjectManagedIdentity for Foundry -> MCP authentication;
    # fall back to CustomKeys only if an explicit MCP_API_KEY_VALUE is configured.
    api_key = os.environ.get("MCP_API_KEY_VALUE", "")

    sub_proc = subprocess.run(
        [az_bin, "account", "show", "--query", "id", "-o", "tsv"],
        capture_output=True, text=True, check=False,
    )
    sub_id = (sub_proc.stdout or "").strip()
    if not sub_id:
        return ""

    conn_name = f"{app_name}-conn"
    arm_uri = (
        f"https://management.azure.com/subscriptions/{sub_id}/resourceGroups/{resource_group}"
        f"/providers/Microsoft.CognitiveServices/accounts/{account_name}"
        f"/projects/{project_name}/connections/{conn_name}?api-version=2025-04-01-preview"
    )
    if api_key:
        props: dict[str, Any] = {
            "authType": "CustomKeys",
            "category": "RemoteTool",
            "credentials": {"keys": {"x-api-key": api_key}},
            "isSharedToAll": True,
            "metadata": {"type": "custom_MCP"},
            "target": mcp_server_url,
        }
    else:
        props = {
            "authType": "ProjectManagedIdentity",
            "audience": os.environ.get("ENTRA_AUDIENCE", "https://ai.azure.com"),
            "category": "RemoteTool",
            "isSharedToAll": True,
            "metadata": {"type": "custom_MCP"},
            "target": mcp_server_url,
        }
    body = {"properties": props}
    body_path = Path.cwd() / f"._{conn_name}.json"
    try:
        body_path.write_text(json.dumps(body), encoding="utf-8")
        proc = subprocess.run(
            [az_bin, "rest", "--method", "put", "--uri", arm_uri, "--body", f"@{body_path}"],
            capture_output=True, text=True, check=False,
        )
        return conn_name if proc.returncode == 0 else ""
    finally:
        if body_path.exists():
            body_path.unlink(missing_ok=True)


def deploy_dedicated_mcp_container_app(
    bundle_dir: str | Path,
    *,
    agent_name: str,
    resource_group: str,
    acr_name: str | None = None,
    containerapp_env: str | None = None,
    containerapp_env_rg: str | None = None,
    environment: str = "prod",
    keyvault_url: str | None = None,
    foundry_endpoint: str | None = None,
    foundry_model: str = "gpt-4.1-mini",
    auth_mode: str | None = None,
    entra_audience: str = "https://ai.azure.com",
) -> dict[str, Any]:
    """Build and deploy a dedicated 1-to-1 ``<agent>-mcp`` Azure Container App."""
    az_bin = _find_az()
    if not az_bin:
        raise RuntimeError("Azure CLI (az) is required to deploy dedicated MCP Container Apps.")

    app_name = _sanitize_app_name(agent_name)
    bundle = Path(bundle_dir).resolve()

    tenant_proc = subprocess.run(
        [az_bin, "account", "show", "--query", "tenantId", "-o", "tsv"],
        capture_output=True, text=True, check=False,
    )
    tenant_id = os.environ.get("ENTRA_TENANT_ID") or (tenant_proc.stdout or "").strip()
    entra_aud = os.environ.get("ENTRA_AUDIENCE") or entra_audience
    resolved_auth = (auth_mode or (MCPAuthMode.ENTRA_ID if tenant_id else MCPAuthMode.MULTI)).lower()

    if resolved_auth in ("entra", "entra_id") and tenant_id:
        env_args = [
            f"MCP_ENVIRONMENT={environment}",
            f"MCP_AUTH_MODE={MCPAuthMode.ENTRA_ID}",
            f"ENTRA_TENANT_ID={tenant_id}",
            f"ENTRA_AUDIENCE={entra_aud}",
            f"FOUNDRY_MODEL={foundry_model}",
        ]
    else:
        env_args = [
            f"MCP_ENVIRONMENT={environment}",
            f"MCP_AUTH_MODE={MCPAuthMode.MULTI}",
            "MCP_ALLOW_UNCONFIGURED_BRIDGE=true",
            f"FOUNDRY_MODEL={foundry_model}",
        ]
    if keyvault_url:
        env_args.append(f"AZURE_KEYVAULT_URL={keyvault_url}")
    if foundry_endpoint:
        env_args.append(f"FOUNDRY_ENDPOINT={foundry_endpoint}")

    if acr_name:
        image_tag = f"{acr_name}.azurecr.io/{app_name}:latest"
        subprocess.run(
            [az_bin, "acr", "build", "--registry", acr_name, "--image", f"{app_name}:latest", str(bundle)],
            check=True,
        )
        cmd = [
            az_bin, "containerapp", "up",
            "--name", app_name,
            "--resource-group", resource_group,
            "--image", image_tag,
            "--ingress", "external",
            "--target-port", "8000",
            "--env-vars", *env_args,
        ]
    else:
        cmd = [
            az_bin, "containerapp", "up",
            "--name", app_name,
            "--resource-group", resource_group,
            "--source", str(bundle),
            "--ingress", "external",
            "--target-port", "8000",
            "--env-vars", *env_args,
        ]

    resolved_env_info: dict[str, Any] | None = None
    if containerapp_env or containerapp_env_rg:
        resolved_env_info = _resolve_containerapp_env(
            az_bin,
            resource_group,
            containerapp_env=containerapp_env,
            containerapp_env_rg=containerapp_env_rg,
            default_name=f"{app_name}-env",
        )
        if resolved_env_info.get("id"):
            cmd.extend(["--environment", resolved_env_info["id"]])
        elif containerapp_env:
            cmd.extend(["--environment", containerapp_env])

    def _list_names(subcmd: list[str]) -> set[str]:
        p = subprocess.run([az_bin, *subcmd, "-g", resource_group, "--query", "[].name", "-o", "tsv"], capture_output=True, text=True, check=False)
        return {ln.strip() for ln in (p.stdout or "").splitlines() if ln.strip()} if p.returncode == 0 else set()

    pre_acrs = _list_names(["acr", "list"])
    pre_laws = _list_names(["monitor", "log-analytics", "workspace", "list"])

    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        err_text = f"{proc.stdout or ''}\n{proc.stderr or ''}"
        if "TasksOperationsNotAllowed" in err_text or "docker" in err_text.lower() or not acr_name:
            resolved_env_info = _deploy_via_blob_bundle(
                az_bin,
                bundle,
                app_name=app_name,
                resource_group=resource_group,
                containerapp_env=containerapp_env,
                containerapp_env_rg=containerapp_env_rg,
                env_args=env_args,
                keyvault_url=keyvault_url,
            )
        else:
            raise subprocess.CalledProcessError(proc.returncode, cmd, output=proc.stdout, stderr=proc.stderr)

    new_acrs = sorted(_list_names(["acr", "list"]) - pre_acrs)
    new_laws = sorted(_list_names(["monitor", "log-analytics", "workspace", "list"]) - pre_laws)
    if new_acrs or new_laws:
        prov_meta_file = bundle.parent / ".af_provisioned.json"
        existing_meta = json.loads(prov_meta_file.read_text(encoding="utf-8")) if prov_meta_file.exists() else {}
        if new_acrs:
            existing_meta["container_registries"] = sorted(set(existing_meta.get("container_registries", [])) | set(new_acrs))
        if new_laws:
            existing_meta["log_analytics_workspaces"] = sorted(set(existing_meta.get("log_analytics_workspaces", [])) | set(new_laws))
        prov_meta_file.write_text(json.dumps(existing_meta, indent=2), encoding="utf-8")
    fqdn_proc = subprocess.run(
        [
            az_bin, "containerapp", "show",
            "--name", app_name,
            "--resource-group", resource_group,
            "--query", "properties.configuration.ingress.fqdn",
            "-o", "tsv",
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    fqdn = (fqdn_proc.stdout or "").strip()
    outbound_ips: list[str] = []
    ip_proc = subprocess.run(
        [
            az_bin, "containerapp", "show",
            "--name", app_name,
            "--resource-group", resource_group,
            "--query", "properties.outboundIpAddresses",
            "-o", "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if ip_proc.returncode == 0 and (ip_proc.stdout or "").strip().startswith("["):
        try:
            outbound_ips = [str(ip).strip() for ip in json.loads(ip_proc.stdout) if str(ip).strip()]
        except Exception:
            pass
    if (resolved_env_info or {}).get("name") and (resolved_env_info or {}).get("resource_group"):
        env_ip_proc = subprocess.run(
            [
                az_bin, "containerapp", "env", "show",
                "-n", resolved_env_info["name"], "-g", resolved_env_info["resource_group"],
                "--query", "properties.staticIp", "-o", "tsv",
            ],
            capture_output=True, text=True, check=False,
        )
        static_ip = (env_ip_proc.stdout or "").strip()
        if static_ip and static_ip not in outbound_ips:
            outbound_ips.append(static_ip)
    mcp_url = f"https://{fqdn}/mcp" if fqdn else ""
    conn_id = ""
    if mcp_url and foundry_endpoint:
        conn_id = _ensure_foundry_mcp_connection(
            az_bin,
            app_name=app_name,
            resource_group=resource_group,
            foundry_endpoint=foundry_endpoint,
            mcp_server_url=mcp_url,
            keyvault_url=keyvault_url,
        )
    return {
        "container_app_name": app_name,
        "mcp_server_url": mcp_url,
        "mcp_project_connection_id": conn_id,
        "bundle_dir": str(bundle),
        "resource_group": resource_group,
        "containerapp_env": (resolved_env_info or {}).get("name") or (containerapp_env or ""),
        "containerapp_env_rg": (resolved_env_info or {}).get("resource_group") or (containerapp_env_rg or ""),
        "containerapp_env_id": (resolved_env_info or {}).get("id") or "",
        "outbound_ips": outbound_ips,
    }


def _run_with_heartbeat(
    cmd: list[str],
    *,
    progress_fn: Any = None,
    label: str = "Working",
    interval: float = 10.0,
    **kwargs: Any,
) -> subprocess.CompletedProcess[str]:
    """Run subprocess.run while emitting periodic progress heartbeats for long operations."""
    done = threading.Event()
    t0 = time.monotonic()

    def _beat() -> None:
        while not done.wait(interval):
            if progress_fn is not None:
                elapsed = int(time.monotonic() - t0)
                progress_fn(f"  -> {label}... ({elapsed}s elapsed)")

    th = threading.Thread(target=_beat, daemon=True) if progress_fn is not None else None
    if th is not None:
        th.start()
    try:
        return subprocess.run(cmd, **kwargs)
    finally:
        done.set()
        if th is not None:
            th.join(timeout=0.5)


def delete_dedicated_mcp_container_app(
    *,
    agent_name: str,
    resource_group: str,
    container_app_name: str | None = None,
    deployments_dir: str | Path | None = None,
    foundry_endpoint: str | None = None,
    progress_fn: Any = None,
) -> dict[str, Any]:
    """Delete the dedicated 1-to-1 ``<agent>-mcp`` Azure Container App and tracked helpers in dependency order."""
    def log(msg: str) -> None:
        if progress_fn is not None:
            progress_fn(msg)

    az_bin = _find_az()
    if not az_bin:
        raise RuntimeError("Azure CLI (az) is required to delete Azure Container Apps.")

    app_name = container_app_name or _sanitize_app_name(agent_name)
    cleaned_helpers: list[str] = []
    failed_cleanups: list[dict[str, str]] = []

    def _del_with_retry(cmd: list[str], *, kind: str, name: str, label: str, attempts: int = 2) -> bool:
        last_err = ""
        for idx in range(attempts):
            p = _run_with_heartbeat(
                cmd,
                progress_fn=progress_fn,
                label=label,
                capture_output=True,
                text=True,
                check=False,
            )
            if p.returncode == 0:
                return True
            last_err = (p.stderr or p.stdout or "").strip()
            if "ResourceNotFound" in last_err or "NotFound" in last_err or "could not be found" in last_err.lower():
                return True
            if idx + 1 < attempts:
                log(f"  -> Retrying {kind} '{name}' deletion in 10s...")
                time.sleep(10)
        failed_cleanups.append({"type": kind, "name": name, "error": last_err[:240]})
        return False

    # 1. Foundry Project Connection (<app_name>-conn) first
    if foundry_endpoint and "/api/projects/" in foundry_endpoint:
        host_part, rest = foundry_endpoint.split("/api/projects/", 1)
        account_name = host_part.replace("https://", "").replace("http://", "").split(".")[0]
        project_name = rest.strip("/").split("/")[0]
        sub_proc = subprocess.run([az_bin, "account", "show", "--query", "id", "-o", "tsv"], capture_output=True, text=True, check=False)
        sub_id = (sub_proc.stdout or "").strip()
        if sub_id and account_name and project_name:
            conn_name = f"{app_name}-conn"
            log(f"  -> Removing Foundry Project Connection '{conn_name}'...")
            arm_uri = (
                f"https://management.azure.com/subscriptions/{sub_id}/resourceGroups/{resource_group}"
                f"/providers/Microsoft.CognitiveServices/accounts/{account_name}"
                f"/projects/{project_name}/connections/{conn_name}?api-version=2025-04-01-preview"
            )
            if _del_with_retry([az_bin, "rest", "--method", "delete", "--uri", arm_uri], kind="foundry_connection", name=conn_name, label=f"Removing Foundry Connection '{conn_name}'", attempts=2):
                cleaned_helpers.append(f"foundry_conn:{conn_name}")

    # 2. Container App (<app_name>) before its Environment / Storage / ACR
    app_deleted = _del_with_retry(
        [az_bin, "containerapp", "delete", "--name", app_name, "--resource-group", resource_group, "--yes"],
        kind="containerapp",
        name=app_name,
        label=f"Deleting Azure Container App '{app_name}'",
        attempts=2,
    )

    # 3. Load ONLY explicitly tracked resources from deployments/.af_provisioned.json (never guess random resources)
    prov_meta: dict[str, Any] = {}
    meta_file = (Path(deployments_dir) / ".af_provisioned.json") if deployments_dir else None
    if meta_file and meta_file.exists():
        try:
            prov_meta = json.loads(meta_file.read_text(encoding="utf-8"))
        except Exception:
            prov_meta = {}

    sa_list = [str(prov_meta.get("storage_account") or "").strip()] if prov_meta.get("storage_account") else []
    acr_list = list(prov_meta.get("container_registries") or [])
    law_list = list(prov_meta.get("log_analytics_workspaces") or [])

    # 4. Container App Environment (<app_name>-env) before Log Analytics Workspace (skip shared/pre-existing envs)
    env_name = f"{app_name}-env"
    pre_existing_envs = set(prov_meta.get("pre_existing_envs") or [])
    if env_name not in pre_existing_envs:
        env_show = subprocess.run([az_bin, "containerapp", "env", "show", "--name", env_name, "--resource-group", resource_group], capture_output=True, text=True, check=False)
        if env_show.returncode == 0:
            log(f"  -> Deleting Container App Environment '{env_name}'...")
            if _del_with_retry(
                [az_bin, "containerapp", "env", "delete", "--name", env_name, "--resource-group", resource_group, "--yes"],
                kind="containerapp_env",
                name=env_name,
                label=f"Deleting Container App Environment '{env_name}'",
                attempts=2,
            ):
                cleaned_helpers.append(f"containerapp_env:{env_name}")

    # 5. Tracked Storage Account, Container Registry, and Log Analytics Workspace
    for sa in sa_list:
        log(f"  -> Deleting tracked Storage Account '{sa}'...")
        if _del_with_retry(
            [az_bin, "storage", "account", "delete", "--name", sa, "--resource-group", resource_group, "--yes"],
            kind="storage_account",
            name=sa,
            label=f"Deleting Storage Account '{sa}'",
            attempts=2,
        ):
            cleaned_helpers.append(f"storage:{sa}")

    for acr in acr_list:
        log(f"  -> Deleting tracked Container Registry '{acr}'...")
        if _del_with_retry(
            [az_bin, "acr", "delete", "--name", acr, "--resource-group", resource_group, "--yes"],
            kind="container_registry",
            name=acr,
            label=f"Deleting Container Registry '{acr}'",
            attempts=2,
        ):
            cleaned_helpers.append(f"acr:{acr}")

    for law in law_list:
        log(f"  -> Deleting tracked Log Analytics Workspace '{law}'...")
        if _del_with_retry(
            [az_bin, "monitor", "log-analytics", "workspace", "delete", "--workspace-name", law, "--resource-group", resource_group, "--force", "true", "--yes"],
            kind="log_analytics_workspace",
            name=law,
            label=f"Deleting Log Analytics Workspace '{law}'",
            attempts=2,
        ):
            cleaned_helpers.append(f"log_analytics:{law}")

    if meta_file and meta_file.exists() and not failed_cleanups:
        meta_file.unlink(missing_ok=True)

    return {
        "container_app_name": app_name,
        "resource_group": resource_group,
        "deleted": app_deleted,
        "cleaned_helpers": cleaned_helpers,
        "failed_cleanups": failed_cleanups,
    }


def _find_gcloud() -> str | None:
    found = shutil.which("gcloud")
    if found:
        return found
    if os.name == "nt":
        win_gc = Path.home() / "AppData" / "Local" / "Google" / "Cloud SDK" / "google-cloud-sdk" / "bin" / "gcloud.CMD"
        if win_gc.exists():
            return str(win_gc)
    return None


def deploy_dedicated_mcp_cloud_run(
    bundle_dir: str | Path,
    *,
    agent_name: str,
    gcp_project: str,
    location: str = "us-central1",
    environment: str = "prod",
    keyvault_url: str | None = None,
    llm_model: str = "gemini-2.5-flash",
) -> dict[str, Any]:
    """Deploy the generated 1-to-1 AgentFrontier MCP server bundle to Google Cloud Run."""
    bundle = Path(bundle_dir).resolve()
    if not bundle.exists():
        raise RuntimeError(f"MCP bundle directory does not exist: {bundle}")

    gc = _find_gcloud()
    if not gc:
        raise RuntimeError("Google Cloud CLI ('gcloud') is required to deploy the dedicated MCP server to Cloud Run.")

    service_name = _sanitize_app_name(agent_name)
    subprocess.run(
        [
            gc, "services", "enable",
            "run.googleapis.com", "cloudbuild.googleapis.com", "artifactregistry.googleapis.com",
            f"--project={gcp_project}", "--quiet",
        ],
        capture_output=True, text=True, check=False,
    )

    # Ensure Cloud Run default compute service account can read Secret Manager secrets
    proj_num_proc = subprocess.run(
        [gc, "projects", "describe", gcp_project, "--format", "value(projectNumber)"],
        capture_output=True, text=True, check=False,
    )
    proj_num = (proj_num_proc.stdout or "").strip()
    if proj_num:
        compute_sa = f"{proj_num}-compute@developer.gserviceaccount.com"
        subprocess.run(
            [
                gc, "projects", "add-iam-policy-binding", gcp_project,
                f"--member=serviceAccount:{compute_sa}",
                "--role=roles/secretmanager.secretAccessor",
                "--quiet",
            ],
            capture_output=True, text=True, check=False,
        )

    env_vars = f"MCP_ENVIRONMENT={environment},MCP_AUTH_MODE=multi,LLM_MODEL={llm_model}"
    if keyvault_url:
        env_vars += f",SECRET_MANAGER_URI={keyvault_url}"

    proc = subprocess.run(
        [
            gc, "run", "deploy", service_name,
            "--source", str(bundle),
            "--region", location,
            "--project", gcp_project,
            "--allow-unauthenticated",
            "--port", "8000",
            "--set-env-vars", env_vars,
            "--quiet",
        ],
        capture_output=True, text=True, check=False,
    )
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise RuntimeError(f"Cloud Run MCP deploy failed for '{service_name}': {err}")

    url_proc = subprocess.run(
        [
            gc, "run", "services", "describe", service_name,
            "--region", location, "--project", gcp_project,
            "--format", "value(status.url)",
        ],
        capture_output=True, text=True, check=False,
    )
    base_url = (url_proc.stdout or "").strip().rstrip("/")
    return {
        "cloud_run_service": service_name,
        "mcp_server_url": f"{base_url}/mcp" if base_url else "",
        "bundle_dir": str(bundle),
        "gcp_project": gcp_project,
        "location": location,
    }


def delete_dedicated_mcp_cloud_run(
    *,
    agent_name: str,
    gcp_project: str,
    location: str = "us-central1",
    service_name: str | None = None,
) -> dict[str, Any]:
    """Delete the dedicated 1-to-1 ``<agent>-mcp`` Google Cloud Run service."""
    gc = _find_gcloud()
    if not gc:
        raise RuntimeError("Google Cloud CLI ('gcloud') is required to delete Cloud Run services.")

    svc = service_name or _sanitize_app_name(agent_name)
    proc = subprocess.run(
        [
            gc, "run", "services", "delete", svc,
            "--region", location,
            "--project", gcp_project,
            "--quiet",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    return {
        "cloud_run_service": svc,
        "gcp_project": gcp_project,
        "location": location,
        "deleted": proc.returncode == 0,
        "stderr": (proc.stderr or "").strip() if proc.returncode != 0 else "",
    }
