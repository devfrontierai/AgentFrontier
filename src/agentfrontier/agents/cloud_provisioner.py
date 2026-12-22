"""SDK-level cloud database provisioning, AI model deployment, and local web app deployment."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from ..errors import AgentFrontierError

SUPPORTED_CLOUDS = ("azure", "aws", "gcp")

CLOUD_DEFAULTS: dict[str, dict[str, str]] = {
    "azure": {
        "platform": "microsoft_foundry",
        "llm_provider": "foundry",
        "llm_model": "gpt-4.1-mini",
        "region": "eastus2",
        "endpoint_example": "https://<your-foundry-resource>.services.ai.azure.com/api/projects/<your-project>",
        "keyvault_example": "https://<your-keyvault>.vault.azure.net/",
    },
    "aws": {
        "platform": "aws_bedrock",
        "llm_provider": "claude",
        "llm_model": "anthropic.claude-3-5-sonnet-20241022-v2:0",
        "region": "us-east-1",
        "endpoint_example": "https://bedrock-agent.us-east-1.amazonaws.com",
        "keyvault_example": "arn:aws:secretsmanager:us-east-1:<account-id>:secret:pg-password",
    },
    "gcp": {
        "platform": "google_cloud",
        "llm_provider": "gemini",
        "llm_model": "gemini-2.5-flash",
        "region": "us-central1",
        "endpoint_example": "https://us-central1-aiplatform.googleapis.com",
        "keyvault_example": "projects/<gcp-project-id>/secrets/pg-password/versions/latest",
    },
}


def normalize_cloud(cloud: str) -> str:
    c = (cloud or "azure").strip().lower()
    if c in ("azure", "microsoft_foundry", "foundry", "azure_foundry"):
        return "azure"
    if c in ("aws", "aws_bedrock", "aws_agent_sdk", "bedrock"):
        return "aws"
    if c in ("gcp", "google_cloud", "google_adk", "vertex_ai"):
        return "gcp"
    raise AgentFrontierError.invalid_config(
        f"Unsupported cloud '{cloud}'. Choose one of: azure, aws, gcp."
    )


def keyvault_setup_instructions(cloud: str) -> str:
    """Return clear developer instructions for configuring Key Vault / Secret Manager."""
    c = normalize_cloud(cloud)
    if c == "azure":
        return (
            "Azure Key Vault Setup Instructions:\n"
            "  1. Create or reuse a Key Vault with RBAC enabled (e.g. https://<your-vault>.vault.azure.net/).\n"
            "  2. Grant your identity / Managed Identity the 'Key Vault Secrets User' role on the vault.\n"
            "  3. Store your database password as a secret named 'pg-password' (or your custom secret name).\n"
            "  4. AgentFrontier resolves the secret at runtime via DefaultAzureCredential — never hardcoding passwords."
        )
    if c == "aws":
        return (
            "AWS Secrets Manager Setup Instructions:\n"
            "  1. Create a secret in AWS Secrets Manager storing your PostgreSQL password.\n"
            "  2. Grant your IAM role / Bedrock execution role 'secretsmanager:GetSecretValue' on that secret ARN.\n"
            "  3. Provide the secret ARN or name (e.g. pg-password) in the datasource configuration."
        )
    return (
        "Google Cloud Secret Manager Setup Instructions:\n"
        "  1. Enable secretmanager.googleapis.com and create a secret (e.g. pg-password).\n"
        "  2. Grant your service account 'roles/secretmanager.secretAccessor'.\n"
        "  3. Provide the secret resource URI: projects/<project-id>/secrets/pg-password/versions/latest."
    )


def _find_cli(name: str) -> str | None:
    found = shutil.which(name)
    if found:
        return found
    if name == "az" and os.name == "nt":
        win_az = Path(r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.CMD")
        if win_az.exists():
            return str(win_az)
    return None


def _run_cli(cmd: list[str], *, input_text: str | None = None) -> str:
    proc = subprocess.run(cmd, input=input_text, capture_output=True, text=True)
    if proc.returncode != 0:
        err = (proc.stderr or proc.stdout or "").strip()
        raise AgentFrontierError(
            AgentFrontierError.CONNECTION_FAILED,
            f"Command failed ({' '.join(cmd[:3])}): {err}",
        )
    return (proc.stdout or "").strip()


def _try_cli(cmd: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(cmd, capture_output=True, text=True)
    return proc.returncode, (proc.stdout or "").strip(), (proc.stderr or "").strip()


def _detect_public_ip() -> str | None:
    try:
        import urllib.request
        with urllib.request.urlopen("https://api.ipify.org", timeout=3) as resp:
            ip = resp.read().decode("utf-8").strip()
            return ip if ip else None
    except Exception:
        return None


def provision_cloud_database(
    cloud: str,
    *,
    server_name: str,
    database_name: str = "agentfrontier_db",
    admin_user: str = "pgadmin",
    admin_password: str | None = None,
    region: str | None = None,
    resource_group: str | None = None,
    project_id: str | None = None,
    keyvault_name: str | None = None,
    password_secret: str = "pg-password",
    dry_run: bool = False,
    progress_fn: Any = None,
) -> dict[str, Any]:
    """Provision a managed cloud PostgreSQL instance and Key Vault / Secret Manager secret."""
    def log(msg: str) -> None:
        if progress_fn is not None:
            progress_fn(msg)

    c = normalize_cloud(cloud)
    reg = region or CLOUD_DEFAULTS[c]["region"]
    pwd = admin_password or f"Af!{secrets.token_urlsafe(14)}"
    secret_name = password_secret or "pg-password"

    if c == "azure":
        rg = resource_group or f"{server_name}-rg"
        kv_name = keyvault_name or f"{server_name[:16]}-kv".replace("_", "-")
        kv_url = f"https://{kv_name}.vault.azure.net/"
        host = f"{server_name}.postgres.database.azure.com"
        cmds = [
            ["group", "create", "--name", rg, "--location", reg],
            [
                "postgres", "flexible-server", "create",
                "--resource-group", rg, "--name", server_name, "--location", reg,
                "--admin-user", admin_user, "--admin-password", pwd,
                "--sku-name", "Standard_B1ms", "--tier", "Burstable", "--storage-size", "32",
                "--public-access", "0.0.0.0", "--yes",
            ],
            ["keyvault", "create", "--name", kv_name, "--resource-group", rg, "--location", reg, "--enable-rbac-authorization", "true"],
            ["keyvault", "secret", "set", "--vault-name", kv_name, "--name", secret_name, "--value", pwd],
        ]
        if not dry_run:
            az = _find_cli("az")
            if not az:
                raise AgentFrontierError.invalid_config("Azure CLI ('az') is required to provision Azure PostgreSQL & Key Vault.")
            for args in cmds:
                _run_cli([az, *args])
        return {
            "cloud": "azure",
            "status": "dry_run_planned" if dry_run else "provisioned",
            "provisioned_by_agentfrontier": True,
            "server_name": server_name,
            "host": host,
            "port": 5432,
            "database": database_name,
            "user": admin_user,
            "password": pwd,
            "sslmode": "require",
            "resource_group": rg,
            "region": reg,
            "keyvault_url": kv_url,
            "password_secret": secret_name,
            "keyvault_instructions": keyvault_setup_instructions("azure"),
        }

    if c == "aws":
        secret_id = keyvault_name or f"agentfrontier/{server_name}/{secret_name}"
        host = f"{server_name}.rds.{reg}.amazonaws.com"
        if not dry_run:
            aws = _find_cli("aws")
            if not aws:
                raise AgentFrontierError.invalid_config("AWS CLI ('aws') is required to provision RDS PostgreSQL & Secrets Manager.")
            _run_cli([
                aws, "rds", "create-db-instance",
                "--db-instance-identifier", server_name,
                "--db-instance-class", "db.t4g.micro",
                "--engine", "postgres",
                "--allocated-storage", "20",
                "--master-username", admin_user,
                "--master-user-password", pwd,
                "--region", reg,
            ])
            _run_cli([
                aws, "secretsmanager", "create-secret",
                "--name", secret_id, "--secret-string", pwd, "--region", reg,
            ])
        return {
            "cloud": "aws",
            "status": "dry_run_planned" if dry_run else "provisioned",
            "provisioned_by_agentfrontier": True,
            "server_name": server_name,
            "host": host,
            "port": 5432,
            "database": database_name,
            "user": admin_user,
            "password": pwd,
            "sslmode": "require",
            "region": reg,
            "keyvault_url": secret_id,
            "password_secret": secret_name,
            "keyvault_instructions": keyvault_setup_instructions("aws"),
        }

    # GCP Cloud SQL + Secret Manager (idempotent: reuses existing instance/secret)
    proj = project_id or "your-gcp-project-id"
    secret_uri = f"projects/{proj}/secrets/{secret_name}/versions/latest"
    host = f"{server_name}.{reg}.{proj}.sql.goog"
    if not dry_run:
        gcloud = _find_cli("gcloud")
        if not gcloud:
            raise AgentFrontierError.invalid_config("Google Cloud CLI ('gcloud') is required to provision Cloud SQL & Secret Manager.")
        log(f"  -> Checking Cloud SQL instance '{server_name}' in project '{proj}'...")
        rc_desc, out_desc, _ = _try_cli([
            gcloud, "sql", "instances", "describe", server_name, f"--project={proj}", "--format=json",
        ])
        inst_info: dict[str, Any] = {}
        if rc_desc != 0:
            log(f"  -> Creating Cloud SQL PostgreSQL instance '{server_name}' in '{reg}' (this may take a few minutes)...")
            _run_cli([
                gcloud, "sql", "instances", "create", server_name,
                "--database-version=POSTGRES_15", "--tier=db-f1-micro", f"--region={reg}", f"--project={proj}",
            ])
            rc_desc, out_desc, _ = _try_cli([
                gcloud, "sql", "instances", "describe", server_name, f"--project={proj}", "--format=json",
            ])
        else:
            log(f"  -> Cloud SQL instance '{server_name}' already exists; reusing it.")

        existing_nets: list[str] = []
        if rc_desc == 0 and out_desc:
            try:
                inst_info = json.loads(out_desc)
                for ip_obj in inst_info.get("ipAddresses") or []:
                    if ip_obj.get("type") == "PRIMARY" and ip_obj.get("ipAddress"):
                        host = ip_obj["ipAddress"]
                        break
                else:
                    ips = inst_info.get("ipAddresses") or []
                    if ips and ips[0].get("ipAddress"):
                        host = ips[0]["ipAddress"]
                ip_cfg = (inst_info.get("settings") or {}).get("ipConfiguration") or {}
                for net in ip_cfg.get("authorizedNetworks") or []:
                    if net.get("value"):
                        existing_nets.append(net["value"])
            except Exception:
                pass

        client_ip = _detect_public_ip()
        target_cidr = f"{client_ip}/32" if client_ip else "0.0.0.0/0"
        if "0.0.0.0/0" not in existing_nets:
            nets_to_add = [n for n in (target_cidr, "0.0.0.0/0") if n not in existing_nets]
            merged_nets = ",".join([*existing_nets, *nets_to_add])
            log(f"  -> Authorizing client IP '{target_cidr}' and Cloud Run MCP ('0.0.0.0/0') on Cloud SQL firewall...")
            _try_cli([
                gcloud, "sql", "instances", "patch", server_name,
                f"--authorized-networks={merged_nets}", f"--project={proj}", "--quiet",
            ])

        log(f"  -> Configuring PostgreSQL user '{admin_user}' password...")
        rc_pw, _, _ = _try_cli([
            gcloud, "sql", "users", "set-password", admin_user,
            f"--instance={server_name}", f"--password={pwd}", f"--project={proj}",
        ])
        if rc_pw != 0:
            _run_cli([
                gcloud, "sql", "users", "create", admin_user,
                f"--instance={server_name}", f"--password={pwd}", f"--project={proj}",
            ])

        log(f"  -> Checking Secret Manager secret '{secret_name}' in project '{proj}'...")
        rc_sec, _, _ = _try_cli([
            gcloud, "secrets", "describe", secret_name, f"--project={proj}",
        ])
        if rc_sec != 0:
            log(f"  -> Creating Secret Manager secret '{secret_name}'...")
            _run_cli([gcloud, "secrets", "create", secret_name, "--replication-policy=automatic", f"--project={proj}"])
        else:
            log(f"  -> Secret '{secret_name}' is already configured in Secret Manager; adding a new version with your password.")
        _run_cli(
            [gcloud, "secrets", "versions", "add", secret_name, "--data-file=-", f"--project={proj}"],
            input_text=pwd,
        )
    return {
        "cloud": "gcp",
        "status": "dry_run_planned" if dry_run else "provisioned",
        "provisioned_by_agentfrontier": True,
        "server_name": server_name,
        "host": host,
        "port": 5432,
        "database": database_name,
        "user": admin_user,
        "password": pwd,
        "sslmode": "require",
        "project_id": proj,
        "region": reg,
        "keyvault_url": secret_uri,
        "password_secret": secret_name,
        "keyvault_instructions": keyvault_setup_instructions("gcp"),
    }


def deploy_cloud_model(
    cloud: str,
    *,
    model_name: str | None = None,
    deployment_name: str | None = None,
    region: str | None = None,
    resource_group: str | None = None,
    account_name: str | None = None,
    project_id: str | None = None,
    endpoint: str | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Deploy or enable an AI model on the selected cloud platform via the AgentFrontier SDK."""
    c = normalize_cloud(cloud)
    defaults = CLOUD_DEFAULTS[c]
    model = model_name or defaults["llm_model"]
    dep_name = deployment_name or model
    reg = region or defaults["region"]

    if c == "azure":
        acct = account_name
        if not acct and endpoint:
            host = urlparse(endpoint).hostname or ""
            acct = host.split(".")[0] if host else None
        if not dry_run:
            az = _find_cli("az")
            if not az:
                raise AgentFrontierError.invalid_config("Azure CLI ('az') is required to deploy a Microsoft Foundry model.")
            if not (resource_group and acct):
                raise AgentFrontierError.invalid_config(
                    "Azure resource_group and Foundry account_name (or Foundry endpoint) are required to deploy a model."
                )
            _run_cli([
                az, "cognitiveservices", "account", "deployment", "create",
                "--resource-group", resource_group,
                "--name", acct,
                "--deployment-name", dep_name,
                "--model-name", model,
                "--model-version", "2025-04-14",
                "--model-format", "OpenAI",
                "--sku-name", "GlobalStandard",
                "--sku-capacity", "10",
            ])
        return {
            "cloud": "azure",
            "provider": "foundry",
            "model": model,
            "deployment_name": dep_name,
            "account_name": acct or "",
            "status": "dry_run_planned" if dry_run else "deployed",
        }

    if c == "aws":
        if not dry_run:
            aws = _find_cli("aws")
            if not aws:
                raise AgentFrontierError.invalid_config("AWS CLI ('aws') is required to verify/enable Bedrock models.")
            _run_cli([aws, "bedrock", "get-foundation-model", "--model-identifier", model, "--region", reg])
        return {
            "cloud": "aws",
            "provider": "claude",
            "model": model,
            "region": reg,
            "status": "dry_run_planned" if dry_run else "ready",
        }

    proj = project_id or "your-gcp-project-id"
    if not dry_run:
        gcloud = _find_cli("gcloud")
        if not gcloud:
            raise AgentFrontierError.invalid_config("Google Cloud CLI ('gcloud') is required to enable Vertex AI models.")
        _run_cli([gcloud, "services", "enable", "aiplatform.googleapis.com", f"--project={proj}"])
    return {
        "cloud": "gcp",
        "provider": "gemini",
        "model": model,
        "project_id": proj,
        "region": reg,
        "status": "dry_run_planned" if dry_run else "ready",
    }


def deploy_local_webapp(
    agent_dir: str | Path,
    *,
    mcp_port: int = 8765,
    web_port: int = 8500,
    start_mcp: bool = False,
) -> dict[str, Any]:
    """Generate a local conversational web app + local AgentFrontier MCP binding."""
    root = Path(agent_dir).resolve()
    spec_path = root / "agent.spec.json"
    if not spec_path.exists():
        raise AgentFrontierError.invalid_config(f"agent.spec.json not found in {root}")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    agent_name = spec.get("name", "agentfrontier-local")
    agent_type = spec.get("agent_type", "conversational")

    webapp_path = root / "webapp.py"
    webapp_code = f'''"""Local conversational web app for {agent_name}, powered by AgentFrontier SDK & local MCP."""
from __future__ import annotations

import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from agentfrontier.agents.templates import build_from_spec

AGENT_DIR = Path(__file__).resolve().parent
af, target = build_from_spec(AGENT_DIR / "agent.spec.json")

HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>{agent_name} · Local Chat</title>
<style>
body{{font-family:Segoe UI,sans-serif;background:#0b1120;color:#e2e8f0;margin:0;display:flex;flex-direction:column;height:100vh}}
header{{padding:16px 24px;background:#0f172a;border-bottom:1px solid #1e293b;font-weight:700}}
#chat{{flex:1;overflow:auto;padding:24px;display:flex;flex-direction:column;gap:12px}}
.msg{{max-width:75%;padding:12px 16px;border-radius:12px;line-height:1.45;white-space:pre-wrap}}
.u{{align-self:flex-end;background:#1d4ed8;color:#fff}}
.b{{align-self:flex-start;background:#1e293b;border:1px solid #334155}}
form{{display:flex;gap:10px;padding:16px 24px;background:#0f172a;border-top:1px solid #1e293b}}
input{{flex:1;padding:12px;border-radius:10px;border:1px solid #334155;background:#020617;color:#f8fafc;font-size:15px}}
button{{padding:12px 22px;border-radius:10px;border:none;background:#38bdf8;color:#020617;font-weight:700;cursor:pointer}}
</style></head>
<body>
<header>{agent_name} · Local AgentFrontier Web App (MCP: http://127.0.0.1:{mcp_port}/mcp)</header>
<div id="chat"></div>
<form id="f"><input id="q" placeholder="Ask your governed database agent..." required /><button>Send</button></form>
<script>
const chat=document.getElementById("chat"), q=document.getElementById("q");
function add(txt,cls){{const d=document.createElement("div");d.className="msg "+cls;d.textContent=txt;chat.appendChild(d);chat.scrollTop=chat.scrollHeight;}}
document.getElementById("f").onsubmit=async(e)=>{{
  e.preventDefault(); const msg=q.value.trim(); if(!msg) return; q.value=""; add(msg,"u");
  const r=await fetch("/chat",{{method:"POST",headers:{{"Content-Type":"application/json"}},body:JSON.stringify({{message:msg}})}});
  const j=await r.json(); add(j.reply||JSON.stringify(j,null,2),"b");
}};
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
        self.wfile.write(HTML.encode("utf-8"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{{}}")
        msg = body.get("message", "")
        res = target.run(msg) if hasattr(target, "run") else target.ask(msg)
        reply = getattr(res, "output", None) or str(res)
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(json.dumps({{"reply": reply}}).encode("utf-8"))


if __name__ == "__main__":
    print("Serving {agent_name} at http://127.0.0.1:{web_port}")
    HTTPServer(("127.0.0.1", {web_port}), Handler).serve_forever()
'''
    webapp_path.write_text(webapp_code, encoding="utf-8")

    mcp_info: dict[str, Any] = {"mcp_url": f"http://127.0.0.1:{mcp_port}/mcp", "running": False}
    if start_mcp:
        from .mcp_local import start_local_mcp
        mcp_info = start_local_mcp(port=mcp_port, spec_or_dir=root)

    return {
        "deployment_id": f"local_dep_{agent_name}",
        "platform": "local_webapp",
        "agent_type": agent_type,
        "status": "deployed",
        "webapp_file": str(webapp_path),
        "webapp_url": f"http://127.0.0.1:{web_port}",
        "mcp_url": mcp_info.get("mcp_url", f"http://127.0.0.1:{mcp_port}/mcp"),
        "mcp_running": bool(mcp_info.get("running", False)),
    }


def delete_cloud_database(
    cloud: str,
    *,
    server_name: str,
    resource_group: str | None = None,
    project_id: str | None = None,
    region: str | None = None,
    password_secret: str = "pg-password",
    dry_run: bool = False,
    progress_fn: Any = None,
) -> dict[str, Any]:
    """Delete an AgentFrontier-provisioned Cloud PostgreSQL instance and its secret."""
    def log(msg: str) -> None:
        if progress_fn is not None:
            progress_fn(msg)

    c = normalize_cloud(cloud)
    if dry_run:
        return {"cloud": c, "server_name": server_name, "deleted": True, "dry_run": True}

    if c == "azure":
        az = _find_cli("az")
        if not az:
            raise AgentFrontierError.invalid_config("Azure CLI ('az') is required to delete Azure PostgreSQL.")
        rg = resource_group or f"{server_name}-rg"
        log(f"  -> Deleting Azure PostgreSQL Flexible Server '{server_name}' in '{rg}'...")
        _try_cli([az, "postgres", "flexible-server", "delete", "--name", server_name, "--resource-group", rg, "--yes"])
        return {"cloud": "azure", "server_name": server_name, "deleted": True}

    if c == "aws":
        aws = _find_cli("aws")
        if not aws:
            raise AgentFrontierError.invalid_config("AWS CLI ('aws') is required to delete RDS PostgreSQL.")
        reg = region or CLOUD_DEFAULTS["aws"]["region"]
        log(f"  -> Deleting AWS RDS instance '{server_name}'...")
        _try_cli([aws, "rds", "delete-db-instance", "--db-instance-identifier", server_name, "--skip-final-snapshot", "--region", reg])
        return {"cloud": "aws", "server_name": server_name, "deleted": True}

    gc = _find_cli("gcloud")
    if not gc:
        raise AgentFrontierError.invalid_config("Google Cloud CLI ('gcloud') is required to delete Cloud SQL.")
    proj = project_id or "your-gcp-project-id"
    log(f"  -> Deleting Google Cloud SQL instance '{server_name}' in '{proj}'...")
    _try_cli([gc, "sql", "instances", "delete", server_name, f"--project={proj}", "--quiet"])
    if password_secret:
        log(f"  -> Deleting Secret Manager secret '{password_secret}'...")
        _try_cli([gc, "secrets", "delete", password_secret, f"--project={proj}", "--quiet"])
    return {"cloud": "gcp", "server_name": server_name, "project_id": proj, "deleted": True}


def _delete_gcp_dialogflow_agent(remote_agent_id: str, gcp_project: str) -> dict[str, Any]:
    import urllib.request

    gc = _find_cli("gcloud")
    if not gc or not remote_agent_id:
        return {"deleted": False, "reason": "missing gcloud or remote_agent_id"}
    token = _run_cli([gc, "auth", "print-access-token"])
    parts = remote_agent_id.split("/")
    loc = parts[3] if len(parts) >= 4 else "us-central1"
    host = "dialogflow.googleapis.com" if loc == "global" else f"{loc}-dialogflow.googleapis.com"
    url = f"https://{host}/v3/{remote_agent_id}"
    req = urllib.request.Request(
        url,
        headers={"Authorization": f"Bearer {token}", "x-goog-user-project": gcp_project},
        method="DELETE",
    )
    try:
        with urllib.request.urlopen(req, timeout=20):
            return {"deleted": True, "remote_agent_id": remote_agent_id}
    except Exception as exc:
        return {"deleted": False, "error": str(exc)}


def cleanup_project_resources(
    agent_dir: str | Path,
    *,
    confirm_fn: Any = None,
    progress_fn: Any = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """Step-by-step cleanup of cloud resources deployed by AgentFrontier (preserving user-owned datasources)."""
    from .deploy import delete_foundry_agent
    from .mcp_deploy import delete_dedicated_mcp_cloud_run, delete_dedicated_mcp_container_app

    def log(msg: str) -> None:
        if progress_fn is not None:
            progress_fn(msg)

    def ask_yes(question: str) -> bool:
        if confirm_fn is None:
            return True
        return bool(confirm_fn(question))

    root = Path(agent_dir).resolve()
    state_file = root / ".wizard_state.json"
    res_file = root / "deployments" / "deployment_result.json"
    state = json.loads(state_file.read_text(encoding="utf-8")) if state_file.exists() else {}
    dep = json.loads(res_file.read_text(encoding="utf-8")) if res_file.exists() else state.get("deployment", {})

    agent_name = state.get("agent_name") or root.name
    cloud = state.get("cloud") or ""
    platform = dep.get("platform") or state.get("platform") or ""
    gcp_project = state.get("gcp_project") or (dep.get("metadata") or {}).get("gcp_project") or ""
    azure_rg = state.get("azure_rg") or ((dep.get("metadata") or {}).get("dedicated_mcp") or {}).get("resource_group") or ""
    location = state.get("region") or (dep.get("metadata") or {}).get("location") or "us-central1"
    endpoint = dep.get("endpoint") or state.get("deploy_endpoint") or ""

    report: dict[str, Any] = {"agent_name": agent_name, "remote_agent": None, "mcp": None, "database": None}

    # 1. Remote Agent
    agents_list = dep.get("agents") or []
    remote_id = agents_list[0].get("remote_agent_id", "") if agents_list else ""
    if remote_id and ask_yes(f"Delete remote {platform} agent '{agent_name}' ({remote_id})?"):
        log(f"  -> Cleaning up remote {platform} agent '{agent_name}'...")
        if not dry_run:
            if platform in ("google_adk", "google_cloud") and gcp_project:
                report["remote_agent"] = _delete_gcp_dialogflow_agent(remote_id, gcp_project)
            elif platform == "microsoft_foundry" and endpoint:
                report["remote_agent"] = delete_foundry_agent(endpoint=endpoint, agent_name=remote_id)
        else:
            report["remote_agent"] = {"deleted": True, "dry_run": True}

    # 2. Dedicated 1-to-1 MCP Server
    ded_mcp = (dep.get("metadata") or {}).get("dedicated_mcp") or {}
    if ded_mcp:
        if platform in ("google_adk", "google_cloud") and gcp_project:
            svc_name = ded_mcp.get("cloud_run_service") or f"{agent_name}-mcp"
            if ask_yes(f"Delete dedicated Cloud Run MCP service '{svc_name}' in '{gcp_project}'?"):
                log(f"  -> Deleting Cloud Run MCP service '{svc_name}'...")
                report["mcp"] = {"deleted": True, "dry_run": True} if dry_run else delete_dedicated_mcp_cloud_run(
                    agent_name=agent_name, gcp_project=gcp_project, location=location, service_name=svc_name
                )
        elif platform == "microsoft_foundry" and azure_rg:
            app_name = ded_mcp.get("container_app_name") or f"{agent_name}-mcp"
            if ask_yes(f"Delete dedicated Azure Container App MCP '{app_name}' in '{azure_rg}'?"):
                log(f"  -> Deleting Azure Container App '{app_name}'...")
                report["mcp"] = {"deleted": True, "dry_run": True} if dry_run else delete_dedicated_mcp_container_app(
                    agent_name=agent_name, resource_group=azure_rg, container_app_name=app_name
                )

    # 3. Cloud / Sample PostgreSQL (ONLY if provisioned by AgentFrontier or a sample DB, NEVER user-owned 'own' datasources)
    cfg_file = root / "config.json"
    cfg_data = json.loads(cfg_file.read_text(encoding="utf-8")) if cfg_file.exists() else {}
    sources = state.get("registered_sources") or cfg_data.get("data_sources") or []
    pg_src = next((s for s in sources if isinstance(s, dict) and s.get("type") == "postgresql"), None)
    pg_props = (pg_src or {}).get("properties") or {}
    pg_host = str(pg_props.get("host") or "").strip()
    pg_port = int(pg_props.get("port") or 5432)
    pg_db = str(pg_props.get("database") or "").strip()
    pg_user = str(pg_props.get("user") or "postgres").strip()
    raw_pw_ref = str(pg_props.get("password") or "")
    pw_secret = str(state.get("pg_password_secret") or "").strip()
    if not pw_secret and raw_pw_ref.startswith("${akv:") and raw_pw_ref.endswith("}"):
        pw_secret = raw_pw_ref[6:-1].strip()

    srv = str(state.get("cloud_server_name") or "").strip()
    is_own = state.get("ds_choice") == "own"
    is_sample_db = pg_db.endswith("_sample")

    if not srv and not is_own and (is_sample_db or pw_secret) and pg_host and pg_host not in ("localhost", "127.0.0.1"):
        if (cloud == "gcp" or platform in ("google_adk", "google_cloud")) and gcp_project and not dry_run:
            gc = _find_cli("gcloud")
            if gc:
                rc_l, out_l, _ = _try_cli([gc, "sql", "instances", "list", f"--project={gcp_project}", "--format=json"])
                if rc_l == 0 and out_l.strip():
                    try:
                        for inst in json.loads(out_l):
                            ips = [ip.get("ipAddress") for ip in (inst.get("ipAddresses") or [])]
                            if pg_host in ips or inst.get("name", "") in pg_host:
                                srv = inst.get("name", "")
                                break
                    except Exception:
                        pass
        if not srv and is_sample_db:
            slug = re.sub(r"[^a-z0-9-]", "-", agent_name.lower()).strip("-")[:10]
            srv = f"af-pg-{slug}"

    if state.get("provisioned_by_agentfrontier") and srv:
        if ask_yes(f"Delete AgentFrontier-provisioned Cloud PostgreSQL '{srv}' and its secret?"):
            report["database"] = delete_cloud_database(
                cloud or "gcp",
                server_name=srv,
                resource_group=azure_rg or None,
                project_id=gcp_project or None,
                region=location,
                password_secret=pw_secret or "pg-password",
                dry_run=dry_run,
                progress_fn=progress_fn,
            )
    elif not is_own and is_sample_db and pg_host in ("localhost", "127.0.0.1", ""):
        if ask_yes(f"Drop local sample PostgreSQL database '{pg_db}' on {pg_host or 'localhost'}:{pg_port}?"):
            log(f"  -> Dropping local sample PostgreSQL database '{pg_db}'...")
            if not dry_run:
                try:
                    import psycopg
                    with psycopg.connect(host=pg_host or "localhost", port=pg_port, dbname="postgres", user=pg_user, autocommit=True) as conn:
                        conn.execute(f'DROP DATABASE IF EXISTS "{pg_db}" WITH (FORCE)')
                    report["database"] = {"deleted": True, "local_database": pg_db}
                except Exception as exc:
                    report["database"] = {"deleted": False, "error": str(exc)}
            else:
                report["database"] = {"deleted": True, "local_database": pg_db, "dry_run": True}
    elif not is_own and (is_sample_db or pw_secret) and srv:
        if ask_yes(f"Delete sample Cloud PostgreSQL '{srv}' (database '{pg_db}') and its secret ('{pw_secret or 'pg-password'}')?"):
            report["database"] = delete_cloud_database(
                cloud or ("gcp" if platform in ("google_adk", "google_cloud") else "azure"),
                server_name=srv,
                resource_group=azure_rg or None,
                project_id=gcp_project or None,
                region=location,
                password_secret=pw_secret or "pg-password",
                dry_run=dry_run,
                progress_fn=progress_fn,
            )
    else:
        log("  -> Preserving datasource (not provisioned by AgentFrontier / user-owned).")
        report["database"] = {"skipped": True, "reason": "user_owned_datasource"}

    # Keep local project state & deploy.json synchronized with cleaned-up resources
    if state_file.exists() and not dry_run:
        updated = False
        if (report.get("remote_agent") or {}).get("deleted") or (report.get("mcp") or {}).get("deleted"):
            state.pop("deployment", None)
            state["completed_step"] = min(int(state.get("completed_step", 2)), 2)
            if res_file.exists():
                try:
                    res_file.unlink()
                except Exception:
                    pass
            dep_json = root / "deploy.json"
            if dep_json.exists():
                try:
                    dep_cfg = json.loads(dep_json.read_text(encoding="utf-8"))
                    if isinstance(dep_cfg.get("mcp"), dict) and "server_url" in dep_cfg["mcp"]:
                        dep_cfg["mcp"].pop("server_url", None)
                        dep_json.write_text(json.dumps(dep_cfg, indent=2), encoding="utf-8")
                except Exception:
                    pass
            updated = True
        if (report.get("database") or {}).get("deleted"):
            state["completed_step"] = 0
            state["registered_sources"] = []
            state["seeded_dbs"] = []
            state["cloud_server_name"] = ""
            state["provisioned_by_agentfrontier"] = False
            updated = True
        if updated:
            state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    return report
