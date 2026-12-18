"""Generalized interactive 3-step AgentFrontier wizard for any domain and database."""

from __future__ import annotations

import getpass
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Callable

from .sample_dbs import SAMPLE_DOMAINS, create_postgres_sample_db, list_sample_domains
from .templates import (
    DEFAULT_POLICY,
    add_datasource_from_config,
    add_governance,
    analyze_task_and_orchestrate,
    deploy_from_spec,
    init_agent_project,
)


def _ask(
    prompt: str,
    default: str = "",
    *,
    input_fn: Callable[[str], str] | None = None,
) -> str:
    reader = input_fn or (lambda p: input(p))
    suffix = f" [{default}]" if default else ""
    val = reader(f"{prompt}{suffix}: ").strip()
    return val or default


def _ask_secret(
    prompt: str,
    default: str = "",
    *,
    input_fn: Callable[[str], str] | None = None,
) -> str:
    if input_fn is not None:
        return _ask(prompt, default, input_fn=input_fn)
    suffix = " [press Enter to use default]" if default else ""
    val = getpass.getpass(f"{prompt}{suffix}: ").strip()
    return val or default


def format_sample_db_table() -> str:
    domains = list_sample_domains()
    lines = [
        "",
        "Available PostgreSQL Sample Databases:",
        f"{'#':<4} {'Name':<25} {'Default DB':<26} Description",
        "-" * 105,
    ]
    for idx, d in enumerate(domains, start=1):
        lines.append(f"{idx:<4} {d['domain']:<25} {d['default_db']:<26} {d['description']}")
    lines.append("-" * 105)
    return "\n".join(lines)


def parse_domain_selection(raw: str) -> list[str]:
    domains = list(SAMPLE_DOMAINS.keys())
    tokens = [t.strip() for t in re.split(r"[\s,]+", raw.strip()) if t.strip()]
    chosen: list[str] = []
    for tok in tokens:
        if tok.isdigit():
            idx = int(tok) - 1
            if 0 <= idx < len(domains) and domains[idx] not in chosen:
                chosen.append(domains[idx])
        elif tok in SAMPLE_DOMAINS and tok not in chosen:
            chosen.append(tok)
    return chosen


def render_architecture_diagram(
    *,
    agent_name: str,
    agent_type: str,
    auth_mode: str,
    platform: str,
    orchestration: dict[str, Any],
    governance_info: dict[str, Any],
    datasources: list[dict[str, Any]],
    keyvault_url: str,
) -> str:
    agents_list = ", ".join(orchestration.get("agents") or [agent_name])
    mode = orchestration.get("mode", "single")
    strategy = orchestration.get("strategy", "single")
    rules_count = governance_info.get("rules_count", 0)
    mcp_name = f"{re.sub(r'[^a-z0-9-]', '-', agent_name.lower()).strip('-')[:28]}-mcp"

    db_lines = []
    for ds in datasources:
        props = ds.get("properties") or {}
        db_lines.append(f"  |-- [{ds['id']}] postgresql://{props.get('host', 'localhost')}:{props.get('port', 5432)}/{props.get('database', ds['id'])}")
    if not db_lines:
        db_lines.append("  |-- (no datasources)")

    kv_line = f"Azure Key Vault: {keyvault_url}" if keyvault_url else "Auth: Direct PostgreSQL credentials"
    lines = [
        "",
        "======================================================================",
        "               AgentFrontier Visual Architecture Plan",
        "======================================================================",
        f"  [User / Client]  (type={agent_type}, auth={auth_mode})",
        "         |",
        "         v",
        f"  [{platform}: {agent_name}]",
        f"     Orchestration : {mode} / strategy={strategy}",
        f"     Agents        : {agents_list}",
        "         |",
        "         v  (MCP over HTTPS + Foundry Project Connection)",
        f"  [Dedicated 1-to-1 AgentFrontier MCP: {mcp_name}]",
        f"     Knowledge Graph    : Auto-indexed schema across {len(datasources)} DB(s)",
        "     Semantic Cache     : FoundryCacheStore (TTL 3600s)",
        f"     Governance Policy  : {rules_count} rule(s) ({governance_info.get('source', 'default')})",
        f"     Secret Resolution  : {kv_line}",
        "         |",
        *db_lines,
        "======================================================================",
        "",
    ]
    return "\n".join(lines)


def run_agent_wizard(
    *,
    input_fn: Callable[[str], str] | None = None,
    output_stream: Any = None,
) -> dict[str, Any]:
    out = output_stream or sys.stdout

    def emit(text: str = "") -> None:
        out.write(text + "\n")
        out.flush()

    emit("======================================================================")
    emit("          AgentFrontier Generalized Agent Builder Wizard")
    emit("======================================================================")

    # --- STEP 1: Select Sample PostgreSQL Databases & Deploy ---
    emit("\n=== STEP 1: Select Sample PostgreSQL Databases & Deploy ===")
    emit(format_sample_db_table())

    selected_domains: list[str] = []
    while not selected_domains:
        sel_raw = _ask("Select 1, 2, or more databases (numbers or names, comma-separated)", "1", input_fn=input_fn)
        selected_domains = parse_domain_selection(sel_raw)
        if not selected_domains:
            emit("Please enter at least one valid number or domain name from the table above.")

    emit(f"Selected domains: {', '.join(selected_domains)}")
    target_env = _ask("PostgreSQL target environment (cloud|local)", "cloud", input_fn=input_fn).lower()

    if target_env == "local":
        pg_host = _ask("Local PostgreSQL Host", "localhost", input_fn=input_fn)
        pg_port = int(_ask("Local PostgreSQL Port", "5432", input_fn=input_fn))
        pg_user = _ask("PostgreSQL Username", "postgres", input_fn=input_fn)
        pg_sslmode = _ask("PostgreSQL sslmode", "prefer", input_fn=input_fn)
        keyvault_url = ""
        pg_password_secret = ""
        pg_raw_password = _ask_secret("PostgreSQL Password", os.environ.get("PG_PASSWORD", ""), input_fn=input_fn)
    else:
        pg_host = _ask("Cloud PostgreSQL Host", "devfrontier-pg-recon-8954.postgres.database.azure.com", input_fn=input_fn)
        pg_port = int(_ask("Cloud PostgreSQL Port", "5432", input_fn=input_fn))
        pg_user = _ask("PostgreSQL Username", "pgadmin", input_fn=input_fn)
        pg_sslmode = _ask("PostgreSQL sslmode", "require", input_fn=input_fn)
        keyvault_url = _ask("Azure Key Vault URL (for managed identity)", "https://devfrontier-kv-8954.vault.azure.net/", input_fn=input_fn)
        pg_password_secret = _ask("Key Vault secret name for PostgreSQL password", "pg-password", input_fn=input_fn)
        pg_raw_password = "" if (keyvault_url and pg_password_secret) else _ask_secret("PostgreSQL Password", "", input_fn=input_fn)

    deploy_dbs = _ask("Deploy and seed selected sample database(s) in PostgreSQL now? (y/n)", "y", input_fn=input_fn)
    seeded_dbs: list[dict[str, Any]] = []
    if deploy_dbs.lower().startswith("y"):
        for dom in selected_domains:
            emit(f"  Seeding PostgreSQL sample DB '{dom}'...")
            db_res = create_postgres_sample_db(
                dom,
                host=pg_host,
                port=pg_port,
                user=pg_user,
                password=pg_raw_password,
                sslmode=pg_sslmode,
                keyvault_url=keyvault_url or None,
                password_secret=pg_password_secret or None,
            )
            seeded_dbs.append(db_res)
            emit(f"    -> Ready: {db_res['database']} on {pg_host}")

    # --- STEP 2: Create Agent, Group Databases, Governance & Visual Architecture ---
    emit("\n=== STEP 2: Agent Specification, Governance & Architecture ===")
    default_name = f"{selected_domains[0]}-agent" if len(selected_domains) == 1 else "multi-domain-agent"
    task_spec = _ask(
        "What do you want your agent to do with this data?",
        f"Analyze {', '.join(selected_domains)} data, detect anomalies/risks, and answer user questions.",
        input_fn=input_fn,
    )
    agent_name = _ask("Agent name", default_name, input_fn=input_fn)
    agent_dir = _ask("Location (directory) to create agent files", str(Path("tmp") / "agentfrontier" / agent_name), input_fn=input_fn)
    agent_type = _ask("Agent type (conversational|autonomous)", "conversational", input_fn=input_fn)
    auth_mode = _ask("Agent auth mode (entra|api_key|oauth2|none)", "entra", input_fn=input_fn)
    platform = _ask("Target cloud/platform (microsoft_foundry|aws_bedrock|google_cloud)", "microsoft_foundry", input_fn=input_fn)
    llm_provider = _ask("LLM provider (foundry|openai|claude|gemini|mock)", "foundry", input_fn=input_fn)
    llm_model = _ask("LLM model name", "gpt-4.1-mini", input_fn=input_fn)

    repo_default_policy = Path(__file__).resolve().parents[3] / "sampleagents" / "default_banking_policy.json"
    default_pol_str = str(repo_default_policy) if repo_default_policy.exists() else ""
    gov_input = _ask("Governance policy JSON file or endpoint URL (leave blank for built-in default)", default_pol_str, input_fn=input_fn)

    init_agent_project(
        agent_dir,
        name=agent_name,
        description=task_spec,
        template="single-analyst",
        platform=platform,
        auth_mode=auth_mode,
        agent_type=agent_type,
        llm_provider=llm_provider,
        llm_model=llm_model,
    )

    registered_sources: list[dict[str, Any]] = []
    for dom in selected_domains:
        db_name = SAMPLE_DOMAINS[dom]["default_db"]
        src_id = f"{dom.replace('-', '_')}_pg"
        props: dict[str, Any] = {
            "host": pg_host,
            "port": pg_port,
            "database": db_name,
            "user": pg_user,
            "sslmode": pg_sslmode,
        }
        if not (keyvault_url and pg_password_secret):
            props["password"] = pg_raw_password
        add_datasource_from_config(
            agent_dir,
            source_type="postgresql",
            source_id=src_id,
            properties=props,
            keyvault_url=keyvault_url or None,
            password_secret=pg_password_secret or None,
        )
        registered_sources.append({"id": src_id, "properties": props})

    orch_res = analyze_task_and_orchestrate(agent_dir, task_text=task_spec)

    if gov_input:
        if gov_input.startswith(("http://", "https://")):
            gov_res = add_governance(agent_dir, policy_endpoint=gov_input)
        else:
            gov_res = add_governance(agent_dir, policy_file=gov_input)
    else:
        default_pol_path = Path(agent_dir) / "policy.json"
        default_pol_path.write_text(json.dumps(DEFAULT_POLICY, indent=2), encoding="utf-8")
        gov_res = add_governance(agent_dir, policy_file=default_pol_path)

    emit(
        render_architecture_diagram(
            agent_name=agent_name,
            agent_type=agent_type,
            auth_mode=auth_mode,
            platform=platform,
            orchestration=orch_res,
            governance_info=gov_res,
            datasources=registered_sources,
            keyvault_url=keyvault_url,
        )
    )

    # --- STEP 3: Unified Deployment (AgentFrontier MCP + Agent together) ---
    emit("=== STEP 3: Unified Deployment (AgentFrontier MCP + Agent together) ===")
    trigger_deploy = _ask("Deploy now? (y/n)", "y", input_fn=input_fn)
    deploy_out: dict[str, Any] = {}
    if trigger_deploy.lower().startswith("y"):
        deploy_platform = _ask("Deployment cloud/platform (microsoft_foundry|aws_bedrock|google_cloud)", platform, input_fn=input_fn)
        deploy_env = _ask("Deployment environment (dev|staging|prod)", "prod", input_fn=input_fn)
        if deploy_platform.lower() in ("aws_bedrock", "aws_agent_sdk", "bedrock"):
            default_ep = "https://bedrock-agent.us-east-1.amazonaws.com"
            ep_prompt = "AWS Bedrock Agent Endpoint / Region URL"
        elif deploy_platform.lower() in ("google_cloud", "google_adk", "gcp", "vertex_ai"):
            default_ep = "https://us-central1-aiplatform.googleapis.com"
            ep_prompt = "Google Cloud Vertex AI Endpoint"
        else:
            default_ep = "https://devfrontierai-eastus2.services.ai.azure.com/api/projects/hospital-reconciliation-proj"
            ep_prompt = "Microsoft Foundry Project Endpoint"
        deploy_endpoint = _ask(ep_prompt, default_ep, input_fn=input_fn)
        azure_rg = ""
        if deploy_platform.lower() in ("microsoft_foundry", "foundry", "azure_foundry"):
            azure_rg = _ask("Azure Resource Group for dedicated 1-to-1 AgentFrontier MCP Container App", "devfrontierai", input_fn=input_fn)
        dry_run_str = _ask("Run as dry-run (local manifest only)? (y/n)", "n", input_fn=input_fn)
        dry_run = dry_run_str.lower().startswith("y")
        api_key = ""
        if not dry_run and deploy_platform.lower() in ("microsoft_foundry", "foundry", "azure_foundry"):
            api_key = _ask_secret("Foundry API Key (leave blank to use 'az login' Entra ID token)", os.environ.get("AZURE_FOUNDRY_API_KEY", ""), input_fn=input_fn)

        emit(f"\nDeploying dedicated 1-to-1 AgentFrontier MCP + Agent to {deploy_platform}...")
        dep = deploy_from_spec(
            agent_dir,
            platform=deploy_platform,
            environment=deploy_env,
            endpoint=deploy_endpoint,
            api_key=api_key or None,
            keyvault_url=keyvault_url or None,
            azure_resource_group=azure_rg or None,
            auto_mcp=True,
            dry_run=dry_run,
        )
        deploy_out = dep.to_dict()
        deploy_out["portal_url"] = dep.metadata.get("portal_url", "")
        emit(json.dumps(deploy_out, indent=2))
    else:
        emit(f"Skipped deployment. Deploy later with: agentfrontier deploy \"{agent_dir}\"")

    return {
        "agent_dir": str(Path(agent_dir).resolve()),
        "agent_name": agent_name,
        "selected_domains": selected_domains,
        "seeded_dbs": seeded_dbs,
        "orchestration": orch_res,
        "governance": gov_res,
        "deployment": deploy_out,
    }
