"""SDK-level cloud database provisioning, AI model deployment, and local web app deployment."""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import time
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
    firewall_mode: str = "enterprise",
    client_ip: str | None = None,
    dry_run: bool = False,
    progress_fn: Any = None,
    confirm_fn: Any = None,
    sku_prompt_fn: Any = None,
) -> dict[str, Any]:
    """Provision a managed cloud PostgreSQL instance and Key Vault / Secret Manager secret."""
    def log(msg: str) -> None:
        if progress_fn is not None:
            progress_fn(msg)

    c = normalize_cloud(cloud)
    reg = region or CLOUD_DEFAULTS[c]["region"]
    pwd = admin_password or f"Af!{secrets.token_urlsafe(14)}"
    secret_name = password_secret or "pg-password"
    fw_mode = "public" if str(firewall_mode or "").strip().lower() == "public" else "enterprise"
    resolved_client_ip = (client_ip or "").strip() or (_detect_public_ip() if not dry_run else "") or ""

    if c == "azure":
        rg = resource_group or f"{server_name}-rg"
        kv_name = keyvault_name or f"{server_name[:16]}-kv".replace("_", "-")
        kv_url = f"https://{kv_name}.vault.azure.net/"
        host = f"{server_name}.postgres.database.azure.com"
        if not dry_run:
            az = _find_cli("az")
            if not az:
                raise AgentFrontierError.invalid_config("Azure CLI ('az') is required to provision Azure PostgreSQL & Key Vault.")
            rc_rg, rg_loc, _ = _try_cli([az, "group", "show", "--name", rg, "--query", "location", "-o", "tsv"])
            if rc_rg == 0:
                log(f"  -> Resource group '{rg}' already exists (location: '{rg_loc.strip() or reg}'); reusing it.")
            else:
                log(f"  -> Creating Azure resource group '{rg}' in '{reg}'...")
                _run_cli([az, "group", "create", "--name", rg, "--location", reg])

            db_sku_used = "Standard_B1ms"
            db_region_used = reg
            rc_pg, _, _ = _try_cli([az, "postgres", "flexible-server", "show", "--resource-group", rg, "--name", server_name])
            if rc_pg == 0:
                log(f"  -> Azure PostgreSQL Flexible Server '{server_name}' already exists; reusing it.")
                _try_cli([az, "postgres", "flexible-server", "update", "--resource-group", rg, "--name", server_name, "--admin-password", pwd])
            else:
                def _create_az_pg(target_reg: str, sku_name: str, tier_name: str) -> tuple[int, str]:
                    nonlocal server_name, host
                    for attempt in range(2):
                        log(f"  -> Creating Azure PostgreSQL Flexible Server '{server_name}' in '{target_reg}' (SKU: {sku_name} / {tier_name})...")
                        rc_c, _, err_c = _try_cli([
                            az, "postgres", "flexible-server", "create",
                            "--resource-group", rg, "--name", server_name, "--location", target_reg,
                            "--admin-user", admin_user, "--admin-password", pwd,
                            "--sku-name", sku_name, "--tier", tier_name, "--storage-size", "32",
                            "--public-access", (resolved_client_ip if (fw_mode == "enterprise" and resolved_client_ip) else ("None" if fw_mode == "enterprise" else "0.0.0.0")), "--yes",
                        ])
                        if rc_c != 0 and attempt == 0 and ("already used" in err_c.lower() or "alreadyexists" in err_c.lower()):
                            new_srv = f"{server_name[:22]}-{secrets.token_hex(3)}"
                            log(f"  -> Server name '{server_name}' is already taken globally in Azure; retrying as '{new_srv}'...")
                            server_name = new_srv
                            host = f"{server_name}.postgres.database.azure.com"
                            continue
                        return rc_c, err_c
                    return rc_c, err_c

                rc_c, err_c = _create_az_pg(reg, "Standard_B1ms", "Burstable")
                if rc_c != 0:
                    if "SkuNotAvailable" in err_c or "not supported in this region" in err_c:
                        log(f"  -> Free-tier SKU 'Standard_B1ms' is not available in '{reg}'. Checking Azure regions where free-tier PostgreSQL is available...")
                        alt_reg = ""
                        for cand in ["eastus", "westus2", "centralus", "northeurope", "westeurope", "southeastasia"]:
                            if cand == reg:
                                continue
                            rc_s, out_s, _ = _try_cli([
                                az, "postgres", "flexible-server", "list-skus", "--location", cand,
                                "--query", "[?supportedFlexibleServerEditions[?name=='Burstable']].supportedFlexibleServerEditions[0].supportedServerSkus[?name=='Standard_B1ms'].name",
                                "-o", "tsv",
                            ])
                            if rc_s == 0 and "Standard_B1ms" in (out_s or ""):
                                alt_reg = cand
                                break
                        created_in_alt = False
                        if alt_reg:
                            use_alt = True if confirm_fn is None else bool(confirm_fn(
                                f"Free-tier SKU 'Standard_B1ms' is unavailable in '{reg}', but IS available in '{alt_reg}'. "
                                f"Create free-tier PostgreSQL in '{alt_reg}' instead? (y/n)"
                            ))
                            if use_alt:
                                rc_a, err_a = _create_az_pg(alt_reg, "Standard_B1ms", "Burstable")
                                if rc_a == 0:
                                    db_region_used = alt_reg
                                    created_in_alt = True
                                else:
                                    err_c = err_a
                        if not created_in_alt:
                            chosen_sku = sku_prompt_fn(reg) if sku_prompt_fn is not None else ""
                            chosen_sku = str(chosen_sku or "").strip()
                            if not chosen_sku:
                                raise AgentFrontierError(
                                    AgentFrontierError.CONNECTION_FAILED,
                                    f"Free-tier SKU 'Standard_B1ms' is unavailable in '{reg}' and no paid SKU was confirmed: {err_c}",
                                )
                            ok_paid = True if confirm_fn is None else bool(confirm_fn(
                                f"Confirm provisioning PAID SKU '{chosen_sku}' in '{reg}'? (y/n)"
                            ))
                            if not ok_paid:
                                raise AgentFrontierError(AgentFrontierError.CONNECTION_FAILED, "PostgreSQL provisioning cancelled (paid SKU not confirmed).")
                            tier_name = "Burstable" if "_B" in chosen_sku else "GeneralPurpose"
                            rc_p, err_p = _create_az_pg(reg, chosen_sku, tier_name)
                            if rc_p != 0:
                                raise AgentFrontierError(AgentFrontierError.CONNECTION_FAILED, f"Azure PostgreSQL create failed: {err_p}")
                            db_sku_used = chosen_sku
                    else:
                        raise AgentFrontierError(AgentFrontierError.CONNECTION_FAILED, f"Azure PostgreSQL create failed: {err_c}")

            if fw_mode == "enterprise":
                if resolved_client_ip:
                    log(f"  -> Applying enterprise firewall rule: allowing local/gateway IP '{resolved_client_ip}' only (MCP Container App IP will be added after Step 3 deploy)...")
                    _try_cli([
                        az, "postgres", "flexible-server", "firewall-rule", "create",
                        "--resource-group", rg, "--server-name", server_name,
                        "--name", "AllowAgentFrontierLocal",
                        "--start-ip-address", resolved_client_ip, "--end-ip-address", resolved_client_ip,
                    ])
                else:
                    log("  -> Enterprise firewall mode active (no local public IP detected; MCP Container App IP will be added after Step 3 deploy).")
            else:
                log("  -> Applying public firewall policy (0.0.0.0 - 255.255.255.255) on Azure PostgreSQL...")
                _try_cli([
                    az, "postgres", "flexible-server", "firewall-rule", "create",
                    "--resource-group", rg, "--server-name", server_name,
                    "--name", "AllowAgentFrontier",
                    "--start-ip-address", "0.0.0.0", "--end-ip-address", "255.255.255.255",
                ])

            rc_kv, _, _ = _try_cli([az, "keyvault", "show", "--name", kv_name, "--resource-group", rg])
            if rc_kv == 0:
                log(f"  -> Azure Key Vault '{kv_name}' already exists; reusing it.")
            else:
                log(f"  -> Creating Azure Key Vault '{kv_name}' in '{reg}' (RBAC enabled)...")
                rc_kvc, _, err_kvc = _try_cli([
                    az, "keyvault", "create", "--name", kv_name, "--resource-group", rg, "--location", reg, "--enable-rbac-authorization", "true"
                ])
                if rc_kvc != 0 and ("already" in err_kvc.lower() or "in use" in err_kvc.lower()):
                    kv_name = f"{kv_name[:18]}-{secrets.token_hex(2)}"
                    kv_url = f"https://{kv_name}.vault.azure.net/"
                    log(f"  -> Key Vault name taken globally; creating '{kv_name}' instead...")
                    _run_cli([az, "keyvault", "create", "--name", kv_name, "--resource-group", rg, "--location", reg, "--enable-rbac-authorization", "true"])
                elif rc_kvc != 0:
                    raise AgentFrontierError(AgentFrontierError.CONNECTION_FAILED, f"Azure Key Vault create failed: {err_kvc}")

                # Pre-assign Key Vault Secrets Officer right after creating an RBAC vault so propagation starts immediately.
                rc_uid, uid_out, _ = _try_cli([az, "ad", "signed-in-user", "show", "--query", "id", "-o", "tsv"])
                rc_vid, vid_out, _ = _try_cli([az, "keyvault", "show", "--name", kv_name, "--resource-group", rg, "--query", "id", "-o", "tsv"])
                if rc_uid == 0 and uid_out.strip() and rc_vid == 0 and vid_out.strip():
                    log(f"  -> Assigning 'Key Vault Secrets Officer' RBAC role on '{kv_name}'...")
                    _try_cli([
                        az, "role", "assignment", "create",
                        "--assignee", uid_out.strip(),
                        "--role", "Key Vault Secrets Officer",
                        "--scope", vid_out.strip(),
                    ])

            log(f"  -> Storing PostgreSQL password in Key Vault '{kv_name}' (secret '{secret_name}')...")
            rc_set, _, err_set = _try_cli([az, "keyvault", "secret", "set", "--vault-name", kv_name, "--name", secret_name, "--value", pwd])
            if rc_set != 0 and ("ForbiddenByRbac" in err_set or "Forbidden" in err_set):
                log(f"  -> Granting 'Key Vault Secrets Officer' RBAC role on '{kv_name}'...")
                rc_uid, uid_out, _ = _try_cli([az, "ad", "signed-in-user", "show", "--query", "id", "-o", "tsv"])
                caller_oid = uid_out.strip() if rc_uid == 0 and uid_out.strip() else ""
                if not caller_oid:
                    m_oid = re.search(r"oid=([0-9a-fA-F-]+)", err_set)
                    if m_oid:
                        caller_oid = m_oid.group(1)
                rc_vid, vid_out, _ = _try_cli([az, "keyvault", "show", "--name", kv_name, "--resource-group", rg, "--query", "id", "-o", "tsv"])
                if caller_oid and rc_vid == 0 and vid_out.strip():
                    _try_cli([
                        az, "role", "assignment", "create",
                        "--assignee", caller_oid,
                        "--role", "Key Vault Secrets Officer",
                        "--scope", vid_out.strip(),
                    ])
                for wait_sec in (10, 15, 20, 20, 25):
                    log(f"  -> Waiting {wait_sec}s for Azure Key Vault RBAC propagation...")
                    time.sleep(wait_sec)
                    rc_set, _, err_set = _try_cli([az, "keyvault", "secret", "set", "--vault-name", kv_name, "--name", secret_name, "--value", pwd])
                    if rc_set == 0:
                        break
            if rc_set != 0:
                raise AgentFrontierError(AgentFrontierError.CONNECTION_FAILED, f"Azure Key Vault secret set failed: {err_set}")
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
            "region": reg if dry_run else db_region_used,
            "sku": "Standard_B1ms" if dry_run else db_sku_used,
            "keyvault_url": kv_url,
            "password_secret": secret_name,
            "firewall_mode": fw_mode,
            "client_ip": resolved_client_ip,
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

        target_cidr = f"{resolved_client_ip}/32" if resolved_client_ip else ""
        if fw_mode == "enterprise":
            if target_cidr and target_cidr not in existing_nets:
                merged_nets = ",".join([*existing_nets, target_cidr])
                log(f"  -> Enterprise Cloud SQL firewall: Authorizing client IP '{target_cidr}' only...")
                _try_cli([
                    gcloud, "sql", "instances", "patch", server_name,
                    f"--authorized-networks={merged_nets}", f"--project={proj}", "--quiet",
                ])
        else:
            public_cidr = "0.0.0.0/0"
            if public_cidr not in existing_nets:
                nets_to_add = [n for n in (target_cidr, public_cidr) if n and n not in existing_nets]
                merged_nets = ",".join([*existing_nets, *nets_to_add])
                log(f"  -> Authorizing client IP '{target_cidr or public_cidr}' and public ('0.0.0.0/0') on Cloud SQL firewall...")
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
        "firewall_mode": fw_mode,
        "client_ip": resolved_client_ip,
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


def allow_mcp_ips_on_cloud_db(
    cloud: str,
    *,
    server_name: str,
    outbound_ips: list[str],
    resource_group: str | None = None,
    project_id: str | None = None,
    progress_fn: Any = None,
) -> list[str]:
    """Allowlist deployed MCP outbound IP(s) on a managed cloud PostgreSQL firewall."""
    def log(msg: str) -> None:
        if progress_fn is not None:
            progress_fn(msg)

    ips = [str(ip).strip() for ip in (outbound_ips or []) if str(ip).strip()]
    if not ips or not server_name:
        return []
    c = normalize_cloud(cloud)
    added: list[str] = []
    if c == "azure" and resource_group:
        az = _find_cli("az")
        if not az:
            return []
        log(f"  -> Adding MCP Container App outbound IP(s) {ips} to Azure PostgreSQL '{server_name}' firewall...")
        for idx, ip in enumerate(ips, 1):
            rc, _, _ = _try_cli([
                az, "postgres", "flexible-server", "firewall-rule", "create",
                "--resource-group", resource_group,
                "--server-name", server_name,
                "--name", f"AllowAgentFrontierMCP_{idx}",
                "--start-ip-address", ip,
                "--end-ip-address", ip,
            ])
            if rc == 0:
                added.append(ip)
    elif c == "gcp" and project_id:
        gcloud = _find_cli("gcloud")
        if not gcloud:
            return []
        rc_d, out_d, _ = _try_cli([gcloud, "sql", "instances", "describe", server_name, f"--project={project_id}", "--format=json"])
        existing_nets: list[str] = []
        if rc_d == 0 and out_d:
            try:
                ip_cfg = (json.loads(out_d).get("settings") or {}).get("ipConfiguration") or {}
                existing_nets = [n["value"] for n in (ip_cfg.get("authorizedNetworks") or []) if n.get("value")]
            except Exception:
                pass
        new_cidrs = [f"{ip}/32" for ip in ips if f"{ip}/32" not in existing_nets]
        if new_cidrs:
            merged = ",".join([*existing_nets, *new_cidrs])
            log(f"  -> Adding MCP outbound IP(s) {new_cidrs} to Cloud SQL '{server_name}' firewall...")
            rc_p, _, _ = _try_cli([gcloud, "sql", "instances", "patch", server_name, f"--authorized-networks={merged}", f"--project={project_id}", "--quiet"])
            if rc_p == 0:
                added.extend(new_cidrs)
    return added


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
    start_webapp: bool | None = None,
) -> dict[str, Any]:
    """Generate a local conversational web app + local AgentFrontier MCP binding."""
    root = Path(agent_dir).resolve()
    spec_path = root / "agent.spec.json"
    if not spec_path.exists():
        raise AgentFrontierError.invalid_config(f"agent.spec.json not found in {root}")
    import agentfrontier
    af_version = getattr(agentfrontier, "__version__", "0.6.3")
    spec = json.loads(spec_path.read_text(encoding="utf-8"))
    agent_name = spec.get("name", "agentfrontier-local")
    agent_type = spec.get("agent_type", "conversational")
    llm_cfg = spec.get("llm") or {}
    llm_provider = str(llm_cfg.get("provider") or "mock")
    llm_model = str(llm_cfg.get("model") or "mock-analyst")

    cfg_path = root / "config.json"
    db_labels: list[str] = []
    if cfg_path.exists():
        try:
            cfg_obj = json.loads(cfg_path.read_text(encoding="utf-8"))
            for ds in cfg_obj.get("data_sources") or []:
                ds_id = str(ds.get("id") or "source")
                ds_type = str(ds.get("type") or "db")
                props = ds.get("properties") or {}
                db_name = props.get("database") or props.get("path") or ""
                host = props.get("host") or ""
                detail = f"{ds_type}: {db_name}" + (f"@{host}" if host else "") if db_name else ds_type
                db_labels.append(f"{ds_id} ({detail})")
        except Exception:
            pass
    if not db_labels:
        for ds in spec.get("data_sources") or []:
            db_labels.append(f"{ds.get('id', 'source')} ({ds.get('type', 'db')})")
    db_summary = ", ".join(db_labels) if db_labels else "No datasource configured"

    webapp_path = root / "webapp.py"
    webapp_code = f'''"""Local conversational web app for {agent_name}, using Local AgentFrontier MCP + Trace UX."""
from __future__ import annotations

import json
import os
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from agentfrontier.agents.llm import LLMConfig, LLMGateway, LLMMessage

AGENT_DIR = Path(__file__).resolve().parent
_env_file = AGENT_DIR / ".env"
if _env_file.exists():
    for _ln in _env_file.read_text(encoding="utf-8").splitlines():
        if "=" in _ln and not _ln.strip().startswith("#"):
            _k, _v = _ln.split("=", 1)
            os.environ.setdefault(_k.strip(), _v.strip())

MCP_URL = "http://127.0.0.1:{mcp_port}/mcp"
LLM_PROVIDER = {llm_provider!r}
LLM_MODEL = {llm_model!r}


def call_mcp(tool_name: str, arguments: dict | None = None) -> tuple[dict, float]:
    t0 = time.monotonic()
    payload = json.dumps({{
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {{"name": tool_name, "arguments": arguments or {{}}}},
    }}).encode("utf-8")
    req = urllib.request.Request(MCP_URL, data=payload, headers={{"Content-Type": "application/json"}}, method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:
        raw = json.loads(resp.read().decode("utf-8"))
    ms = round((time.monotonic() - t0) * 1000, 1)
    content = (raw.get("result") or {{}}).get("content") or []
    parsed = json.loads(content[0]["text"]) if (content and isinstance(content[0], dict) and "text" in content[0]) else raw
    return parsed, ms


def run_agent_via_mcp(question: str) -> tuple[str, list[dict]]:
    trace: list[dict] = []
    src_res, ms1 = call_mcp("list_sources", {{}})
    sources = src_res.get("sources") or []
    trace.append({{"step": 1, "tool": "list_sources", "ms": ms1, "sources": [s.get("id") for s in sources]}})
    if not sources:
        return "No data sources found in local AgentFrontier MCP.", trace
    source_id = sources[0]["id"]

    gen_res, ms2 = call_mcp("generate_sql", {{"question": question, "source": source_id}})
    diag_gen = gen_res.get("diagnostics") or {{}}
    sql_to_run = gen_res.get("governed_sql") or gen_res.get("raw_sql") or ""
    trace.append({{
        "step": 2,
        "tool": "generate_sql",
        "ms": ms2,
        "source": source_id,
        "sql": sql_to_run,
        "cache_hit": bool((diag_gen.get("semantic_cache") or {{}}).get("cache_hit")),
        "masked_fields": (gen_res.get("governance") or {{}}).get("masked_fields", []),
    }})
    if not sql_to_run:
        return f"Could not generate SQL: {{json.dumps(gen_res)}}", trace

    run_res, ms3 = call_mcp("run_query", {{"sql": sql_to_run, "source": source_id}})
    rows = run_res.get("rows") or []
    diag_run = run_res.get("diagnostics") or {{}}
    trace.append({{
        "step": 3,
        "tool": "run_query",
        "ms": ms3,
        "row_count": len(rows),
        "governance_applied": bool(diag_run.get("governance_applied")),
    }})

    summary_lines = [f"Source: {{source_id}} | Rows: {{len(rows)}} | Model: {{LLM_PROVIDER}}/{{LLM_MODEL}}"]
    for r in rows[:20]:
        summary_lines.append("• " + " | ".join(f"{{k}}: {{v}}" for k, v in r.items()))
    fallback = "\\n".join(summary_lines) if rows else f"No matching rows returned from {{source_id}}."

    if LLM_PROVIDER != "mock" and rows:
        try:
            gw = LLMGateway(LLMConfig(provider=LLM_PROVIDER, model=LLM_MODEL))
            prompt = f"User question: {{question}}\\nGoverned MCP query results (PII-masked):\\n{{json.dumps(rows[:20], default=str)}}\\nProvide a concise, accurate analyst response."
            llm_out = gw.complete([LLMMessage(role="user", content=prompt)])
            if llm_out and getattr(llm_out, "text", None):
                return llm_out.text, trace
        except Exception:
            pass
    return fallback, trace


HTML = """<!doctype html>
<html><head><meta charset="utf-8"><title>{agent_name} · Local Chat</title>
<style>
body{{font-family:Inter,Segoe UI,sans-serif;background:#090d16;color:#e2e8f0;margin:0;display:flex;flex-direction:column;height:100vh}}
header{{padding:14px 24px;background:#0f172a;border-bottom:1px solid #1e293b;display:flex;justify-content:space-between;align-items:center;gap:12px;flex-wrap:wrap}}
.title{{font-size:15px;font-weight:700;color:#f8fafc}}
.sub{{font-size:12px;color:#94a3b8;margin-top:2px}}
.badges{{display:flex;gap:8px;flex-wrap:wrap}}
.badge{{background:#1e293b;border:1px solid #334155;padding:5px 11px;border-radius:999px;font-size:12px;color:#38bdf8}}
.badge.db{{color:#34d399;border-color:#065f46;background:#064e3b33}}
.badge.mcp{{color:#a78bfa;border-color:#4c1d95;background:#2e106533}}
#chat{{flex:1;overflow:auto;padding:24px;display:flex;flex-direction:column;gap:14px;max-width:980px;width:100%;margin:0 auto;box-sizing:border-box}}
.welcome{{background:#111827;border:1px solid #1f2937;border-radius:14px;padding:18px 20px}}
.welcome h3{{margin:0 0 6px;font-size:15px;color:#f8fafc}}
.welcome p{{margin:0 0 12px;font-size:13px;color:#94a3b8}}
.chips{{display:flex;gap:8px;flex-wrap:wrap}}
.chip{{background:#1e293b;border:1px solid #334155;color:#cbd5e1;padding:6px 12px;border-radius:999px;font-size:12px;cursor:pointer}}
.chip:hover{{border-color:#38bdf8;color:#38bdf8}}
.msg{{max-width:82%;padding:12px 16px;border-radius:12px;line-height:1.5;white-space:pre-wrap;font-size:14px}}
.u{{align-self:flex-end;background:#1d4ed8;color:#fff}}
.b{{align-self:flex-start;background:#111827;border:1px solid #1f2937}}
details.trace{{margin-top:10px;font-size:12px;color:#94a3b8;background:#090d16;border:1px solid #1e293b;border-radius:8px;padding:6px 10px}}
details.trace summary{{cursor:pointer;color:#38bdf8;font-weight:600}}
details.trace pre{{margin:6px 0 0;white-space:pre-wrap;color:#cbd5e1;font-size:11.5px}}
.bar{{background:#0f172a;border-top:1px solid #1e293b;padding:14px 24px}}
form{{display:flex;gap:10px;max-width:980px;margin:0 auto}}
input{{flex:1;padding:12px 14px;border-radius:10px;border:1px solid #334155;background:#020617;color:#f8fafc;font-size:14px}}
button.send{{padding:12px 22px;border-radius:10px;border:none;background:#38bdf8;color:#020617;font-weight:700;cursor:pointer}}
footer.brand{{background:#060a14;border-top:1px solid #1e293b;padding:10px 24px;font-size:11.5px;color:#64748b;display:flex;justify-content:space-between;align-items:center;gap:16px;flex-wrap:wrap}}
footer.brand a{{color:#38bdf8;text-decoration:none}}
footer.brand a:hover{{text-decoration:underline}}
footer.brand .disc{{color:#94a3b8;max-width:720px}}
</style></head>
<body>
<header>
  <div>
    <div class="title">{agent_name} · AgentFrontier™ v{af_version} Local Studio</div>
    <div class="sub">Generated by AgentFrontier™ v{af_version} · Governed NL2SQL, PII Masking &amp; Semantic Cache over Local MCP</div>
  </div>
  <div class="badges">
    <span class="badge">Model: {llm_provider} / {llm_model}</span>
    <span class="badge db">Database: {db_summary}</span>
    <span class="badge mcp">MCP: http://127.0.0.1:{mcp_port}/mcp</span>
  </div>
</header>
<div id="chat">
  <div class="welcome">
    <h3>Connected to {db_summary}</h3>
    <p>Every question runs through your Local AgentFrontier MCP server (<code>list_sources</code> → <code>generate_sql</code> → <code>run_query</code>) using <strong>{llm_provider} / {llm_model}</strong> with governance policies enforced.</p>
    <div class="chips">
      <button class="chip" onclick="sendPrompt('List all available tables and columns')">List all tables</button>
      <button class="chip" onclick="sendPrompt('Show top 5 records')">Show top 5 records</button>
      <button class="chip" onclick="sendPrompt('Analyze key risks and summarize findings')">Analyze risks</button>
    </div>
  </div>
</div>
<div class="bar"><form id="f"><input id="q" placeholder="Ask your governed database agent..." required /><button class="send">Send</button></form></div>
<footer class="brand">
  <div class="disc"><strong>Disclaimer:</strong> Local developer agent generated for testing &amp; evaluation. AI-generated SQL and responses may be inaccurate — verify outputs, safeguard credentials, and validate governance policies before production use.</div>
  <div>Generated by <strong>AgentFrontier™ v{af_version}</strong> · <a href="https://devfrontierai.com" target="_blank" rel="noopener">devfrontierai.com</a> · <a href="https://github.com/devfrontierai/AgentFrontier" target="_blank" rel="noopener">GitHub</a></div>
</footer>
<script>
const chat=document.getElementById("chat"), q=document.getElementById("q");
function add(txt,cls,trace){{
  const d=document.createElement("div"); d.className="msg "+cls; d.textContent=txt;
  if(trace&&trace.length){{
    const det=document.createElement("details"); det.className="trace";
    const sum=document.createElement("summary"); sum.textContent="Agent Trace ("+trace.length+" MCP calls)";
    const pre=document.createElement("pre"); pre.textContent=JSON.stringify(trace,null,2);
    det.appendChild(sum); det.appendChild(pre); d.appendChild(det);
  }}
  chat.appendChild(d); chat.scrollTop=chat.scrollHeight; return d;
}}
async function sendPrompt(text){{
  const msg=(text||q.value).trim(); if(!msg) return; q.value=""; add(msg,"u");
  const wait=add("Running governed MCP tools...","b");
  try{{
    const r=await fetch("/chat",{{method:"POST",headers:{{"Content-Type":"application/json"}},body:JSON.stringify({{message:msg}})}});
    const j=await r.json(); wait.remove(); add(j.reply||JSON.stringify(j,null,2),"b",j.trace);
  }}catch(err){{ wait.textContent="Error: "+err; }}
}}
document.getElementById("f").onsubmit=(e)=>{{e.preventDefault(); sendPrompt();}};
</script></body></html>"""


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200); self.send_header("Content-Type", "text/html"); self.end_headers()
        self.wfile.write(HTML.encode("utf-8"))

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0"))
        body = json.loads(self.rfile.read(length) or b"{{}}")
        msg = body.get("message", "")
        try:
            reply, trace = run_agent_via_mcp(msg)
        except Exception as exc:
            reply, trace = f"MCP call error ({{MCP_URL}}): {{exc}}", []
        self.send_response(200); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(json.dumps({{"reply": reply, "model": f"{{LLM_PROVIDER}}/{{LLM_MODEL}}", "trace": trace}}, default=str).encode("utf-8"))


if __name__ == "__main__":
    print("Serving {agent_name} ({llm_provider}/{llm_model}) at http://127.0.0.1:{web_port} via MCP {mcp_port}")
    HTTPServer(("127.0.0.1", {web_port}), Handler).serve_forever()
'''
    webapp_path.write_text(webapp_code, encoding="utf-8")

    mcp_url = f"http://127.0.0.1:{mcp_port}/mcp"
    mcp_health_url = f"http://127.0.0.1:{mcp_port}/health"
    mcp_info: dict[str, Any] = {"mcp_url": mcp_url, "running": False}
    mcp_health = "not_started"
    mcp_health_detail = ""
    if start_mcp:
        from .local_mcp import start_local_mcp
        import urllib.request
        mcp_info = start_local_mcp(port=mcp_port, project_dir=root)
        mcp_health = "failed"
        for _ in range(5):
            try:
                with urllib.request.urlopen(mcp_health_url, timeout=2) as hr:
                    if hr.status == 200:
                        mcp_health = "ok"
                        mcp_health_detail = hr.read().decode("utf-8", errors="ignore")
                        break
            except Exception as exc:
                mcp_health_detail = str(exc)
                time.sleep(0.5)

    webapp_url = f"http://127.0.0.1:{web_port}"
    should_start_web = start_mcp if start_webapp is None else bool(start_webapp)
    webapp_pid: int | None = None
    webapp_health = "not_started"
    webapp_log = root / "deployments" / "webapp.log"
    if should_start_web:
        import sys as _sys
        webapp_log.parent.mkdir(parents=True, exist_ok=True)
        log_fh = open(webapp_log, "w", encoding="utf-8")
        popen_kw: dict[str, Any] = {"cwd": str(root), "stdout": log_fh, "stderr": log_fh}
        if os.name == "nt":
            popen_kw["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
        else:
            popen_kw["start_new_session"] = True
        proc_web = subprocess.Popen([_sys.executable, str(webapp_path)], **popen_kw)
        webapp_pid = proc_web.pid
        webapp_health = "failed"
        import urllib.request
        for _ in range(10):
            if proc_web.poll() is not None:
                break
            try:
                with urllib.request.urlopen(webapp_url, timeout=2) as wr:
                    if wr.status == 200:
                        webapp_health = "ok"
                        break
            except Exception:
                time.sleep(0.5)

    stop_web_cmd = f"taskkill /PID {webapp_pid} /F" if (webapp_pid and os.name == "nt") else (f"kill {webapp_pid}" if webapp_pid else "Press Ctrl+C in the web app terminal")

    return {
        "deployment_id": f"local_dep_{agent_name}",
        "platform": "local_webapp",
        "agent_type": agent_type,
        "status": "deployed",
        "project_dir": str(root),
        "webapp_file": str(webapp_path),
        "webapp_url": webapp_url,
        "webapp_pid": webapp_pid,
        "webapp_health": webapp_health,
        "webapp_log": str(webapp_log),
        "mcp_url": mcp_info.get("mcp_url", mcp_url),
        "mcp_health_url": mcp_health_url,
        "mcp_health": mcp_health,
        "mcp_health_detail": mcp_health_detail,
        "mcp_running": bool(mcp_info.get("running", False)) or mcp_health == "ok",
        "mcp_start_cmd": f'agentfrontier start --dir "{root}" --port {mcp_port}',
        "mcp_stop_cmd": "agentfrontier stop",
        "mcp_status_cmd": "agentfrontier status",
        "webapp_start_cmd": f'python "{webapp_path}"',
        "webapp_stop_cmd": stop_web_cmd,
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
    confirm_fn: Any = None,
    sku_prompt_fn: Any = None,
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
        kv_name = f"{server_name[:16]}-kv".replace("_", "-")
        rc_kv, _, _ = _try_cli([az, "keyvault", "show", "--name", kv_name, "--resource-group", rg])
        if rc_kv == 0:
            log(f"  -> Deleting Azure Key Vault '{kv_name}' in '{rg}'...")
            _try_cli([az, "keyvault", "delete", "--name", kv_name, "--resource-group", rg])
        return {"cloud": "azure", "server_name": server_name, "keyvault": kv_name, "deleted": True}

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
                foundry_names = [str(a.get("remote_agent_id", "")).split(":")[0] for a in agents_list if a.get("remote_agent_id")]
                res_list = delete_foundry_agent(endpoint=endpoint, agent_names=foundry_names or [remote_id.split(":")[0]])
                report["remote_agent"] = {"deleted": True, "results": res_list}
        else:
            report["remote_agent"] = {"deleted": True, "dry_run": True}

    # 2. Dedicated 1-to-1 MCP Server
    ded_mcp = (dep.get("metadata") or {}).get("dedicated_mcp") or {}
    if platform in ("google_adk", "google_cloud") and gcp_project and ded_mcp:
        svc_name = ded_mcp.get("cloud_run_service") or f"{agent_name}-mcp"
        if ask_yes(f"Delete dedicated Cloud Run MCP service '{svc_name}' in '{gcp_project}'?"):
            log(f"  -> Deleting Cloud Run MCP service '{svc_name}'...")
            report["mcp"] = {"deleted": True, "dry_run": True} if dry_run else delete_dedicated_mcp_cloud_run(
                agent_name=agent_name, gcp_project=gcp_project, location=location, service_name=svc_name
            )
    elif platform == "microsoft_foundry" and azure_rg:
        from .mcp_deploy import _sanitize_app_name

        app_name = ded_mcp.get("container_app_name") or _sanitize_app_name(agent_name)
        has_app = bool(ded_mcp)
        if not has_app and not dry_run:
            az_cli = _find_cli("az")
            if az_cli:
                rc_ca, _, _ = _try_cli([az_cli, "containerapp", "show", "-n", app_name, "-g", azure_rg, "--query", "name", "-o", "tsv"])
                has_app = rc_ca == 0
        if has_app and ask_yes(f"Delete dedicated Azure Container App MCP '{app_name}' in '{azure_rg}'?"):
            log(f"  -> Deleting Azure Container App '{app_name}'...")
            report["mcp"] = {"deleted": True, "dry_run": True} if dry_run else delete_dedicated_mcp_container_app(
                agent_name=agent_name,
                resource_group=azure_rg,
                container_app_name=app_name,
                deployments_dir=root / "deployments",
                foundry_endpoint=endpoint,
                progress_fn=progress_fn,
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
            state["recreate_from_saved"] = True
            if state.get("cloud_server_name") and not state.get("saved_cloud_server_name"):
                state["saved_cloud_server_name"] = state["cloud_server_name"]
            state["registered_sources"] = []
            state["seeded_dbs"] = []
            state["cloud_server_name"] = ""
            state["provisioned_by_agentfrontier"] = False
            updated = True
        if updated:
            state_file.write_text(json.dumps(state, indent=2), encoding="utf-8")

    failed_items = list((report.get("mcp") or {}).get("failed_cleanups") or [])
    if failed_items:
        report["manual_cleanup_required"] = failed_items
        log("\n  [WARNING] Some cloud resources failed to delete after retry and require manual cleanup:")
        for item in failed_items:
            log(f"    - {item.get('type')}: {item.get('name')} ({item.get('error', 'delete failed')})")

    return report


def estimate_monthly_cost(
    cloud: str,
    *,
    model: str = "",
    llm_provider: str = "",
    provisioned_db: bool = False,
    db_sku: str = "",
    has_cloud_mcp: bool = True,
) -> dict[str, Any]:
    """Return an estimated monthly USD cost breakdown for running the deployed agent locally or on Azure, GCP, or AWS."""
    raw_cloud = (cloud or "").strip().lower()
    if raw_cloud == "local":
        items: list[dict[str, Any]] = [
            {"component": "Local Database + Local MCP + Web App", "min_usd": 0.0, "max_usd": 0.0, "note": "Runs locally (no cloud hosting charges)"},
        ]
        prov = (llm_provider or "").strip().lower()
        if prov and prov != "mock":
            items.append({
                "component": f"Cloud LLM API ({prov}: {model or prov})",
                "min_usd": 1.0,
                "max_usd": 10.0,
                "note": "Pay-as-you-go API tokens only (reduced by Semantic Cache)",
            })
        else:
            items.append({"component": f"Local / Mock LLM ({model or 'mock-analyst'})", "min_usd": 0.0, "max_usd": 0.0, "note": "No external LLM API charges"})
        total_min = round(sum(i["min_usd"] for i in items), 2)
        total_max = round(sum(i["max_usd"] for i in items), 2)
        return {"cloud": "local", "currency": "USD", "items": items, "total_min_usd": total_min, "total_max_usd": total_max}

    c = normalize_cloud(cloud) if cloud else "azure"
    items = []

    if c == "azure":
        if provisioned_db:
            sku = db_sku or "Standard_B1ms"
            if sku == "Standard_B1ms":
                items.append({"component": "Azure PostgreSQL Flexible Server (Standard_B1ms)", "min_usd": 0.0, "max_usd": 15.0, "note": "$0 for 12 mos on Azure Free Account, ~$12-15/mo paid"})
            else:
                items.append({"component": f"Azure PostgreSQL Flexible Server ({sku})", "min_usd": 45.0, "max_usd": 95.0, "note": "Paid compute tier + 32 GiB storage"})
        items.append({"component": "Azure Key Vault", "min_usd": 0.0, "max_usd": 1.0, "note": "~$0.03 per 10k secret operations"})
        if has_cloud_mcp:
            items.append({"component": "Azure Container Apps (1-to-1 MCP, 0.5 vCPU)", "min_usd": 0.0, "max_usd": 22.0, "note": "$0-5 idle (scale-to-zero) / ~$18-22 always-on"})
        items.append({"component": f"Microsoft Foundry ({model or 'gpt-4.1-mini'})", "min_usd": 5.0, "max_usd": 15.0, "note": "Pay-as-you-go tokens (reduced by Semantic Cache)"})
    elif c == "gcp":
        if provisioned_db:
            items.append({"component": "Cloud SQL PostgreSQL (db-f1-micro)", "min_usd": 9.0, "max_usd": 12.0, "note": "Shared-core micro instance + 10 GB SSD"})
        items.append({"component": "Google Secret Manager", "min_usd": 0.06, "max_usd": 0.50, "note": "$0.06/active secret version + access ops"})
        if has_cloud_mcp:
            items.append({"component": "Google Cloud Run (1-to-1 MCP)", "min_usd": 0.0, "max_usd": 10.0, "note": "Free tier covers light traffic; scales to zero"})
        items.append({"component": f"Vertex AI / Conversational Agents ({model or 'gemini-2.5-flash'})", "min_usd": 5.0, "max_usd": 15.0, "note": "Pay-as-you-go tokens + Playbook turns"})
    else:
        if provisioned_db:
            items.append({"component": "AWS RDS PostgreSQL (db.t4g.micro)", "min_usd": 0.0, "max_usd": 14.0, "note": "$0 for 12 mos on AWS Free Tier, ~$12-14/mo paid"})
        items.append({"component": "AWS Secrets Manager", "min_usd": 0.40, "max_usd": 1.00, "note": "$0.40/secret/month"})
        if has_cloud_mcp:
            items.append({"component": "AWS App Runner / ECS (1-to-1 MCP)", "min_usd": 5.0, "max_usd": 20.0, "note": "Pay per active vCPU/memory"})
        items.append({"component": f"Amazon Bedrock ({model or 'claude-3-5-sonnet'})", "min_usd": 5.0, "max_usd": 20.0, "note": "On-demand token pricing"})

    total_min = round(sum(i["min_usd"] for i in items), 2)
    total_max = round(sum(i["max_usd"] for i in items), 2)
    return {"cloud": c, "currency": "USD", "items": items, "total_min_usd": total_min, "total_max_usd": total_max}
