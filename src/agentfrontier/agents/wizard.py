"""Generalized interactive 3-step AgentFrontier wizard wrapping the AgentFrontier SDK."""

from __future__ import annotations

import getpass
import json
import os
import re
import shutil
import sys
import time
from pathlib import Path
from typing import Any, Callable

from ..sdk import AgentFrontier
from .cloud_provisioner import CLOUD_DEFAULTS, keyvault_setup_instructions, normalize_cloud
from .sample_dbs import SAMPLE_DOMAINS, create_postgres_sample_db, list_sample_domains
from .templates import (
    DEFAULT_POLICY,
    add_datasource_from_config,
    add_governance,
    analyze_task_and_orchestrate,
    deploy_from_spec,
    init_agent_project,
)

STATE_FILENAME = ".wizard_state.json"


class _WizardGracefulExit(Exception):
    """Raised when the user confirms exiting the wizard via Ctrl+C."""


def _confirm_ctrl_c_exit(reader: Callable[[str], str]) -> bool:
    try:
        ans = reader("\nCtrl+C detected. Are you sure you want to exit? (y/n) [example: y]: ").strip().lower()
    except (KeyboardInterrupt, EOFError):
        return True
    return not ans or ans.startswith("y")


def _normalize_sslmode(val: str, default: str = "disable") -> str:
    v = (val or "").strip().lower()
    if v in ("no", "off", "false", "0", "none", "disable"):
        return "disable"
    if v in ("yes", "on", "true", "1", "require"):
        return "require"
    return v or default


def _ask(
    prompt: str,
    default: str = "",
    *,
    input_fn: Callable[[str], str] | None = None,
) -> str:
    reader = input_fn or (lambda p: input(p))
    suffix = f" [example: {default}]" if default else ""
    while True:
        try:
            val = reader(f"{prompt}{suffix}: ").strip()
            return val or default
        except KeyboardInterrupt:
            if _confirm_ctrl_c_exit(reader):
                raise _WizardGracefulExit()


def _ask_secret(
    prompt: str,
    default: str = "",
    *,
    input_fn: Callable[[str], str] | None = None,
) -> str:
    if input_fn is not None:
        return _ask(prompt, default, input_fn=input_fn)
    # Use standard input() so Ctrl+V and right-click paste work reliably in Windows PowerShell/cmd.
    suffix = " [press Enter to use default]" if default else ""
    while True:
        try:
            val = input(f"{prompt}{suffix}: ").strip()
            return val or default
        except KeyboardInterrupt:
            if _confirm_ctrl_c_exit(lambda p: input(p)):
                raise _WizardGracefulExit()


def _save_state(agent_dir: Path, state: dict[str, Any]) -> None:
    agent_dir.mkdir(parents=True, exist_ok=True)
    (agent_dir / STATE_FILENAME).write_text(json.dumps(state, indent=2), encoding="utf-8")


def _discover_existing_projects(base_dir: Path | None = None) -> list[dict[str, Any]]:
    root = base_dir or (Path("tmp") / "agentfrontier")
    if not root.exists() or not root.is_dir():
        return []
    found: list[dict[str, Any]] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir():
            continue
        state_file = child / STATE_FILENAME
        spec_file = child / "agent.spec.json"
        if state_file.exists():
            try:
                st = json.loads(state_file.read_text(encoding="utf-8"))
                found.append({
                    "dir": child,
                    "name": st.get("agent_name") or child.name,
                    "completed_step": int(st.get("completed_step", 0)),
                    "env_mode": st.get("env_mode", "cloud"),
                    "cloud": st.get("cloud", ""),
                    "state": st,
                })
                continue
            except Exception:
                pass
        if spec_file.exists():
            try:
                sp = json.loads(spec_file.read_text(encoding="utf-8"))
                dep_file = child / "deploy.json"
                dep = json.loads(dep_file.read_text(encoding="utf-8")) if dep_file.exists() else {}
                plat = sp.get("platform", "microsoft_foundry")
                if plat in ("langgraph", "local_webapp"):
                    env_m, cld = "local", "local"
                elif plat in ("aws_bedrock", "aws_agent_sdk", "bedrock"):
                    env_m, cld = "cloud", "aws"
                elif plat in ("google_cloud", "google_adk", "gcp", "vertex_ai"):
                    env_m, cld = "cloud", "gcp"
                else:
                    env_m, cld = "cloud", "azure"
                inferred_state = {
                    "agent_name": sp.get("name") or child.name,
                    "agent_dir": str(child),
                    "env_mode": env_m,
                    "cloud": cld,
                    "platform": plat,
                    "azure_rg": (dep.get("mcp") or {}).get("resource_group") or dep.get("resource_group") or "",
                    "gcp_project": dep.get("gcp_project") or "",
                    "region": dep.get("location") or "",
                    "deploy_endpoint": dep.get("endpoint") or "",
                    "completed_step": 2,
                    "registered_sources": sp.get("data_sources", []),
                }
                _save_state(child, inferred_state)
                found.append({
                    "dir": child,
                    "name": inferred_state["agent_name"],
                    "completed_step": 2,
                    "env_mode": env_m,
                    "cloud": cld,
                    "state": inferred_state,
                })
            except Exception:
                pass
    return found


def format_existing_projects_table(projects: list[dict[str, Any]]) -> str:
    """Return a formatted table of existing agent projects with name, path, mode, cloud, and step."""
    lines = [
        "",
        "Existing Agent Projects:",
        "  #   Name                       Mode    Cloud   Step  Path",
        "  --  -------------------------  ------  ------  ----  ----------------------------------------",
    ]
    for idx, p in enumerate(projects, start=1):
        cld = p.get("cloud") or ("local" if p.get("env_mode") == "local" else "azure")
        lines.append(
            f"  {idx:<2}  {str(p['name'])[:25]:<25}  {str(p.get('env_mode','cloud')):<6}  {str(cld):<6}  {p.get('completed_step',0)}/3   {p['dir']}"
        )
    lines.append("")
    return "\n".join(lines)


def format_sample_db_table() -> str:
    """Return a clean numbered table of all built-in PostgreSQL sample domains."""
    domains = list_sample_domains()
    lines = [
        "",
        "Available Sample PostgreSQL Databases:",
        "  #   Domain                     Database               Description",
        "  --  -------------------------  ---------------------  ----------------------------------------------------",
    ]
    for idx, d in enumerate(domains, start=1):
        lines.append(f"  {idx:<2}  {d['domain']:<25}  {d['default_db']:<21}  {d['description'][:52]}")
    lines.append("")
    return "\n".join(lines)


def format_supported_datasources(af: AgentFrontier) -> str:
    """Return a clean list of all datasource types supported by AgentFrontier."""
    defs = af.list_definitions()
    names = sorted({d.name for d in defs})
    lines = ["", "Supported AgentFrontier Datasource Types:"]
    for i in range(0, len(names), 4):
        lines.append("  " + "  |  ".join(f"{n:<18}" for n in names[i : i + 4]))
    lines.append("")
    return "\n".join(lines)


def parse_domain_selection(raw: str) -> list[str]:
    """Parse comma-separated numbers or domain names into validated domain keys."""
    domains = [d["domain"] for d in list_sample_domains()]
    chosen: list[str] = []
    for token in re.split(r"[,\s]+", (raw or "").strip()):
        if not token:
            continue
        if token.isdigit():
            idx = int(token) - 1
            if 0 <= idx < len(domains) and domains[idx] not in chosen:
                chosen.append(domains[idx])
        elif token in SAMPLE_DOMAINS and token not in chosen:
            chosen.append(token)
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
    keyvault_url: str = "",
) -> str:
    """Render an ASCII visual architecture of the AgentFrontier deployment plan."""
    mode = orchestration.get("mode", "single")
    agents = orchestration.get("agents", ["primary-analyst"])
    ds_labels = [f"{d['id']} ({d.get('type', 'postgresql')})" for d in datasources]
    lines = [
        "",
        "======================================================================",
        "           AgentFrontier Visual Architecture Plan",
        "======================================================================",
        f"  [User / Analyst] --({auth_mode})--> [{agent_name}] ({agent_type}, {mode})",
        f"         |                                  |  Platform: {platform}",
        f"         |                                  |  Agents:   {', '.join(agents)}",
        "         |                                  v",
        "         |                      [AgentFrontier MCP Server]",
        "         |                        |-- Knowledge Graph (NL2SQL)",
        f"         |                        |-- Governance ({governance_info.get('rule_count', 1)} rules)",
        f"         |                        |-- Secret Store ({keyvault_url or 'direct/local'})",
        "         |                                  |",
        "         +----------------------------------+",
        "                                            v",
    ]
    for idx, label in enumerate(ds_labels):
        prefix = "  +-- " if idx == len(ds_labels) - 1 else "  |-- "
        lines.append(f"                                  {prefix}{label}")
    lines.append("======================================================================\n")
    return "\n".join(lines)


def _prompt_own_datasource(
    af: AgentFrontier,
    *,
    env_mode: str,
    cloud: str,
    input_fn: Callable[[str], str] | None,
    emit: Callable[[str], None],
) -> tuple[str, str, dict[str, Any], str, str]:
    """Prompt connection fields for a developer's own existing datasource."""
    emit(format_supported_datasources(af))
    ds_type = _ask("Datasource type from list above", "postgresql", input_fn=input_fn).lower()
    src_id = _ask("Logical datasource ID", f"{ds_type.replace('-', '_')}_src", input_fn=input_fn)
    props: dict[str, Any] = {}
    keyvault_url = ""
    password_secret = ""

    if ds_type in ("postgresql", "mysql", "sqlserver", "oracle", "redshift"):
        props["host"] = _ask("Database Host", "localhost" if env_mode == "local" else "db.example.com", input_fn=input_fn)
        default_port = {"postgresql": "5432", "mysql": "3306", "sqlserver": "1433", "oracle": "1521", "redshift": "5439"}.get(ds_type, "5432")
        props["port"] = int(_ask("Database Port", default_port, input_fn=input_fn))
        props["database"] = _ask("Database Name", "app_db", input_fn=input_fn)
        props["user"] = _ask("Database Username", "postgres" if ds_type == "postgresql" else "admin", input_fn=input_fn)
        if ds_type == "postgresql":
            if env_mode == "local":
                props["sslmode"] = "disable"
            else:
                props["sslmode"] = _normalize_sslmode(_ask("PostgreSQL sslmode (require|prefer|disable)", "require", input_fn=input_fn), "require")
        if env_mode == "cloud":
            emit("\n" + keyvault_setup_instructions(cloud) + "\n")
            keyvault_url = _ask("Key Vault / Secret Manager URI (leave blank to enter password)", "", input_fn=input_fn)
            if keyvault_url:
                password_secret = _ask("Secret name for DB password", "pg-password", input_fn=input_fn)
        if not (keyvault_url and password_secret):
            props["password"] = _ask_secret("Database Password", "", input_fn=input_fn)
    elif ds_type == "sqlite":
        props["path"] = _ask("SQLite file path", "./data/sample.db", input_fn=input_fn)
    elif ds_type == "snowflake":
        props["account"] = _ask("Snowflake Account", "xy12345.us-east-1", input_fn=input_fn)
        props["warehouse"] = _ask("Snowflake Warehouse", "COMPUTE_WH", input_fn=input_fn)
        props["database"] = _ask("Snowflake Database", "ANALYTICS", input_fn=input_fn)
        props["schema"] = _ask("Snowflake Schema", "PUBLIC", input_fn=input_fn)
        props["user"] = _ask("Snowflake User", "svc_agent", input_fn=input_fn)
        props["password"] = _ask_secret("Snowflake Password", "", input_fn=input_fn)
    elif ds_type == "bigquery":
        props["project"] = _ask("BigQuery GCP Project ID", "my-gcp-project", input_fn=input_fn)
        props["dataset"] = _ask("BigQuery Dataset", "analytics", input_fn=input_fn)
    elif ds_type in ("local_files", "s3", "gcs"):
        key = "root" if ds_type == "local_files" else "bucket"
        props[key] = _ask(f"Target {key}", "./data" if ds_type == "local_files" else "my-enterprise-bucket", input_fn=input_fn)
    else:
        raw_kv = _ask("Connection JSON properties", '{"host": "localhost"}', input_fn=input_fn)
        props = json.loads(raw_kv)

    return ds_type, src_id, props, keyvault_url, password_secret


def run_agent_wizard(
    *,
    input_fn: Callable[[str], str] | None = None,
    output_stream: Any = None,
    projects_root: str | Path | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    out = output_stream or sys.stdout
    wizard_t0 = time.monotonic()
    af = AgentFrontier.create()

    def _fmt_elapsed(secs: float) -> str:
        s = max(0, int(secs))
        m, rem = divmod(s, 60)
        return f"{m}m {rem}s" if m else f"{rem}s"
    base_dir = Path(projects_root) if projects_root else (Path("tmp") / "agentfrontier")

    def emit(text: str = "") -> None:
        out.write(text + "\n")
        out.flush()

    import agentfrontier
    af_version = getattr(agentfrontier, "__version__", "0.6.3")

    emit("======================================================================")
    emit(f"       AgentFrontier™ v{af_version} — Generalized Agent Builder Wizard")
    emit("  DevFrontierAI (https://devfrontierai.com)")
    emit("  GitHub: https://github.com/devfrontierai/AgentFrontier")
    emit("  NOTE: Values in [example: ...] are samples — use your own env.")
    emit("======================================================================")

    # --- PRE-STEP: Resume/Delete Existing Project or Create New (Project Name & Location first!) ---
    state: dict[str, Any] = {}
    agent_path: Path | None = None

    def _handle_graceful_exit() -> dict[str, Any]:
        if agent_path is not None and state:
            _save_state(agent_path, state)
            emit(f"\n  -> State saved to {agent_path / STATE_FILENAME}. Exiting gracefully (you can Resume anytime).")
        else:
            emit("\n  -> Exiting wizard gracefully.")
        return {
            "interrupted": True,
            "agent_dir": str(agent_path.resolve()) if agent_path is not None else "",
            "agent_name": state.get("agent_name", ""),
            "completed_step": int(state.get("completed_step", 0)) if state else 0,
        }

    try:
        existing = _discover_existing_projects(base_dir)
        preselected_name = ""
        if existing:
            emit(format_existing_projects_table(existing))
            choice_raw = _ask(
                "Work on an existing project or create a new one? (existing|new, or enter # / name)",
                "new",
                input_fn=input_fn,
            )
            chosen: dict[str, Any] | None = None
            low = choice_raw.strip().lower()
            if low == "existing":
                pick = _ask("Select project # or name", "1", input_fn=input_fn).strip()
                if pick.isdigit() and 1 <= int(pick) <= len(existing):
                    chosen = existing[int(pick) - 1]
                else:
                    chosen = next((p for p in existing if p["name"].lower() == pick.lower()), None)
            elif choice_raw.isdigit() and 1 <= int(choice_raw) <= len(existing):
                chosen = existing[int(choice_raw) - 1]
            elif low != "new":
                chosen = next((p for p in existing if p["name"].lower() == low), None)
                if chosen is None:
                    preselected_name = choice_raw.strip()

            if chosen is not None:
                action = _ask(f"Action for '{chosen['name']}' (resume|delete)", "resume", input_fn=input_fn).lower()
                if action.startswith("d"):
                    if chosen.get("env_mode") == "cloud":
                        do_cloud_clean = _ask("Cleanup deployed cloud resources before deleting? (y/n)", "y", input_fn=input_fn).lower().startswith("y")
                        if do_cloud_clean:
                            af.cleanup_project(
                                chosen["dir"],
                                confirm_fn=lambda q: _ask(f"{q} (y/n)", "y", input_fn=input_fn).lower().startswith("y"),
                                progress_fn=emit,
                                dry_run=dry_run,
                            )
                    del_local = _ask(
                        f"Delete local project folder '{chosen['dir']}'? (Choose 'n' to keep for redeployment) (y/n)",
                        "n",
                        input_fn=input_fn,
                    ).lower().startswith("y")
                    if del_local:
                        shutil.rmtree(chosen["dir"], ignore_errors=True)
                        emit(f"  -> Deleted local project '{chosen['name']}' ({chosen['dir']}).")
                        return {
                            "env_mode": chosen.get("env_mode", "cloud"),
                            "cloud": chosen.get("cloud", "azure"),
                            "agent_dir": str(Path(chosen["dir"]).resolve()),
                            "agent_name": chosen["name"],
                            "deleted_local": True,
                        }
                    else:
                        st_keep = dict(chosen["state"])
                        st_keep["completed_step"] = min(2, int(st_keep.get("completed_step", 2)))
                        _save_state(Path(chosen["dir"]), st_keep)
                        emit(f"  -> Kept local project '{chosen['name']}' for redeployment.")
                        return {
                            "env_mode": st_keep.get("env_mode", "cloud"),
                            "cloud": st_keep.get("cloud", "azure"),
                            "agent_dir": str(Path(chosen["dir"]).resolve()),
                            "agent_name": chosen["name"],
                            "deleted_local": False,
                            "cloud_cleaned": True,
                        }
                else:
                    state = dict(chosen["state"])
                    emit(f"  -> Resuming '{chosen['name']}' from Step {min(3, chosen['completed_step'] + 1)}...")

        if not state:
            agent_name = preselected_name or _ask("Agent project name", "my-enterprise-agent", input_fn=input_fn)
            agent_dir = _ask("Project directory to create/save agent files", str(base_dir / agent_name), input_fn=input_fn)
            emit("\n=== Environment & Target Platform (strictly one mode for entire flow) ===")
            env_mode = _ask("Where will you run & deploy? (local|cloud)", "cloud", input_fn=input_fn).lower()
            if env_mode not in ("local", "cloud"):
                env_mode = "cloud"

            cloud = "azure"
            platform = "langgraph"
            azure_rg = ""
            gcp_project = ""
            region = ""
            deploy_endpoint = ""

            if env_mode == "local":
                emit(
                    "Local mode selected:\n"
                    "  - All database, AI model, MCP, and web app steps will run strictly locally."
                )
            else:
                while True:
                    cloud_raw = _ask("Which cloud? (azure|gcp) [AWS coming soon]", "azure", input_fn=input_fn)
                    if cloud_raw.strip().lower() == "aws":
                        emit("  [Note] AWS Bedrock support is coming soon (not supported in this version). Please choose 'azure' or 'gcp'.")
                        continue
                    cloud = normalize_cloud(cloud_raw)
                    break
                c_def = CLOUD_DEFAULTS[cloud]
                platform = c_def["platform"]
                region = _ask(f"{cloud.upper()} Region / Location", c_def["region"], input_fn=input_fn)
                if cloud == "azure":
                    azure_rg = _ask("Azure Resource Group", "devfrontierai", input_fn=input_fn)
                    deploy_endpoint = _ask("Microsoft Foundry Project Endpoint", c_def["endpoint_example"], input_fn=input_fn)
                elif cloud == "aws":
                    deploy_endpoint = _ask("AWS Bedrock Agent Endpoint", f"https://bedrock-agent.{region}.amazonaws.com", input_fn=input_fn)
                else:
                    gcp_project = _ask("Google Cloud Project ID", "my-gcp-project", input_fn=input_fn)
                    deploy_endpoint = _ask("Google Cloud Vertex AI Endpoint", f"https://{region}-aiplatform.googleapis.com", input_fn=input_fn)

            state = {
                "agent_name": agent_name,
                "agent_dir": agent_dir,
                "env_mode": env_mode,
                "cloud": cloud,
                "platform": platform,
                "azure_rg": azure_rg,
                "gcp_project": gcp_project,
                "region": region,
                "deploy_endpoint": deploy_endpoint,
                "completed_step": 0,
                "selected_domains": [],
                "seeded_dbs": [],
                "registered_sources": [],
                "keyvault_url": "",
                "provisioned_by_agentfrontier": False,
                "cloud_server_name": "",
            }
            _save_state(Path(agent_dir), state)

        agent_name = state["agent_name"]
        agent_dir = state["agent_dir"]
        agent_path = Path(agent_dir)
        env_mode = state["env_mode"]
        cloud = state.get("cloud", "azure")
        platform = state.get("platform", "microsoft_foundry")
        azure_rg = state.get("azure_rg", "")
        gcp_project = state.get("gcp_project", "")
        region = state.get("region", "")
        deploy_endpoint = state.get("deploy_endpoint", "")
        completed_step = int(state.get("completed_step", 0))

        # Verify live cloud datasource existence on resume if Step 1 was previously marked done
        if completed_step >= 1 and not dry_run and env_mode == "cloud" and state.get("cloud_server_name"):
            srv_chk = str(state["cloud_server_name"])
            db_exists = True
            if cloud == "azure" and azure_rg:
                az_cli = shutil.which("az") or shutil.which("az.cmd") or shutil.which("az.CMD")
                if az_cli:
                    p_chk = subprocess.run([az_cli, "postgres", "flexible-server", "show", "-g", azure_rg, "-n", srv_chk], capture_output=True, text=True, check=False)
                    db_exists = p_chk.returncode == 0
            elif cloud == "gcp" and gcp_project:
                gc_cli = shutil.which("gcloud") or shutil.which("gcloud.CMD")
                if gc_cli:
                    p_chk = subprocess.run([gc_cli, "sql", "instances", "describe", srv_chk, f"--project={gcp_project}"], capture_output=True, text=True, check=False)
                    db_exists = p_chk.returncode == 0
            if not db_exists:
                emit(f"  -> Detected that Cloud PostgreSQL '{srv_chk}' was deleted; resetting to Step 1.")
                state["saved_cloud_server_name"] = srv_chk
                completed_step = 0
                state["completed_step"] = 0
                state["recreate_from_saved"] = True
                _save_state(agent_path, state)

        # --- STEP 1: Enterprise Data Source Setup ---
        recreate_saved = bool(state.get("recreate_from_saved")) and (agent_path / "agent.spec.json").exists()
        did_step1_recreate = False
        if completed_step < 1 and recreate_saved:
            emit("\n=== STEP 1: Enterprise Data Source Setup (saved project config) ===")
            selected_domains = list(state.get("selected_domains") or [])
            if not selected_domains and (agent_path / "config.json").exists():
                try:
                    _cfg_tmp = json.loads((agent_path / "config.json").read_text(encoding="utf-8"))
                    for _ds in _cfg_tmp.get("data_sources") or []:
                        _dbn = str((_ds.get("properties") or {}).get("database") or "")
                        for _dom, _meta in SAMPLE_DOMAINS.items():
                            if _meta["default_db"] == _dbn:
                                selected_domains.append(_dom)
                except Exception:
                    pass
            if not selected_domains:
                selected_domains = ["banking-loan"]
            srv_name = str(state.get("saved_cloud_server_name") or f"af-pg-{selected_domains[0][:10]}")
            emit(f"  Saved Step 1 Info: Domain(s)={', '.join(selected_domains)} | Env={env_mode} | Cloud={cloud.upper()} | Server={srv_name}")
            if _ask(f"Continue Step 1 with this saved config? (y/n)", "y", input_fn=input_fn).lower().startswith("y"):
                did_step1_recreate = True
            else:
                recreate_saved = False
        elif completed_step >= 1:
            emit("\n=== STEP 1: Enterprise Data Source Setup ===")
            emit("  -> Step 1 already completed (datasource ready); moving to Step 2.")

        if completed_step < 1 and did_step1_recreate:
                emit("\n=== STEP 1: Enterprise Data Source Setup (re-creating from saved project config) ===")
                selected_domains = list(state.get("selected_domains") or [])
                if not selected_domains and (agent_path / "config.json").exists():
                    try:
                        _cfg_tmp = json.loads((agent_path / "config.json").read_text(encoding="utf-8"))
                        for _ds in _cfg_tmp.get("data_sources") or []:
                            _dbn = str((_ds.get("properties") or {}).get("database") or "")
                            for _dom, _meta in SAMPLE_DOMAINS.items():
                                if _meta["default_db"] == _dbn:
                                    selected_domains.append(_dom)
                    except Exception:
                        pass
                if not selected_domains:
                    selected_domains = ["banking-loan"]
                emit(f"  -> Re-using saved sample domain(s): {', '.join(selected_domains)}")
                seeded_dbs = []
                registered_sources = []
                keyvault_url = ""
                pg_password_secret = ""
                provisioned_by_af = False
                cloud_server_name = ""
                pg_user = "pgadmin"
                if env_mode == "cloud":
                    srv_name = str(state.get("saved_cloud_server_name") or f"af-pg-{selected_domains[0][:10]}")
                    emit(f"  -> Re-provisioning PostgreSQL '{srv_name}' & secret store on {cloud.upper()}...")
                    prov = af.provision_cloud_database(
                        cloud,
                        server_name=srv_name,
                        database_name=SAMPLE_DOMAINS[selected_domains[0]]["default_db"],
                        admin_user=pg_user,
                        admin_password=None,
                        region=region,
                        resource_group=azure_rg or None,
                        project_id=gcp_project or None,
                        firewall_mode=str(state.get("firewall_mode") or "enterprise"),
                        client_ip=state.get("client_ip") or None,
                        dry_run=dry_run,
                        progress_fn=emit,
                        confirm_fn=lambda q: _ask(q, "y", input_fn=input_fn).lower().startswith("y"),
                        sku_prompt_fn=lambda r: _ask(
                            f"Enter an Azure PostgreSQL SKU available in '{r}' (e.g. Standard_B2s, Standard_D2ds_v4) or blank to cancel",
                            "",
                            input_fn=input_fn,
                        ),
                    )
                    provisioned_by_af = True
                    cloud_server_name = prov["server_name"]
                    state["db_sku"] = prov.get("sku", "")
                    pg_host = prov["host"]
                    pg_port = prov["port"]
                    pg_raw_password = prov["password"]
                    keyvault_url = prov["keyvault_url"]
                    pg_password_secret = prov["password_secret"]
                    pg_sslmode = prov["sslmode"]
                else:
                    pg_host, pg_port, pg_user, pg_raw_password, pg_sslmode = "localhost", 5432, "postgres", "", "disable"
                for dom in selected_domains:
                    db_name = SAMPLE_DOMAINS[dom]["default_db"]
                    emit(f"  Seeding PostgreSQL sample DB '{dom}'...")
                    if dry_run:
                        s_res = {
                            "domain": dom,
                            "connection_config": {
                                "id": f"{dom.replace('-', '_')}_pg",
                                "type": "postgresql",
                                "properties": {"host": pg_host, "port": pg_port, "database": db_name, "user": pg_user, "sslmode": pg_sslmode},
                            },
                        }
                    else:
                        s_res = create_postgres_sample_db(
                            dom, host=pg_host, port=pg_port, user=pg_user,
                            password=pg_raw_password, keyvault_url=keyvault_url or None,
                            password_secret=pg_password_secret or None, sslmode=pg_sslmode,
                        )
                    seeded_dbs.append(s_res)
                    registered_sources.append(s_res["connection_config"])
                state.update({
                    "selected_domains": selected_domains,
                    "seeded_dbs": seeded_dbs,
                    "registered_sources": registered_sources,
                    "keyvault_url": keyvault_url,
                    "provisioned_by_agentfrontier": provisioned_by_af,
                    "cloud_server_name": cloud_server_name,
                    "completed_step": 1,
                })
                _save_state(agent_path, state)
        elif completed_step < 1:
            emit("\n=== STEP 1: Enterprise Data Source Setup ===")
            ds_choice = _ask("Do you have your own datasource or want a sample datasource? (own|sample)", "sample", input_fn=input_fn).lower()

            selected_domains: list[str] = []
            seeded_dbs: list[dict[str, Any]] = []
            registered_sources: list[dict[str, Any]] = []
            keyvault_url = ""
            pg_password_secret = ""
            provisioned_by_af = False
            cloud_server_name = ""

            if ds_choice == "own":
                ds_type, src_id, props, keyvault_url, pg_password_secret = _prompt_own_datasource(
                    af, env_mode=env_mode, cloud=cloud, input_fn=input_fn, emit=emit
                )
                registered_sources.append({
                    "id": src_id,
                    "type": ds_type,
                    "properties": props,
                    "keyvault_url": keyvault_url,
                    "password_secret": pg_password_secret,
                })
            else:
                emit(format_sample_db_table())
                while not selected_domains:
                    sel_raw = _ask("Select 1, 2, or more sample databases (numbers or names)", "1", input_fn=input_fn)
                    selected_domains = parse_domain_selection(sel_raw)
                    if not selected_domains:
                        emit("Please enter at least one valid number or domain name from the table above.")
                emit(f"Selected sample domains: {', '.join(selected_domains)}")

                has_pg = _ask(
                    f"Do you already have a {env_mode.upper()} PostgreSQL instance? (y/n)",
                    "y",
                    input_fn=input_fn,
                ).lower().startswith("y")
                pg_host = "localhost"
                pg_port = 5432
                pg_user = "postgres" if env_mode == "local" else "pgadmin"
                pg_sslmode = "disable" if env_mode == "local" else "require"
                pg_raw_password = ""

                if not has_pg and env_mode == "cloud":
                    auto_prov = _ask(
                        f"Automatically provision PostgreSQL + Secret Store + sample DB on {cloud.upper()}? (y/n)",
                        "y",
                        input_fn=input_fn,
                    ).lower().startswith("y")
                    if auto_prov:
                        srv_name = _ask("New Cloud PostgreSQL Server Name", f"af-pg-{selected_domains[0][:10]}", input_fn=input_fn)
                        user_pwd = _ask_secret(
                            "PostgreSQL password to set & store in Key Vault/Secret Manager (blank to auto-generate)",
                            "",
                            input_fn=input_fn,
                        )
                        fw_raw = _ask(
                            "Database firewall policy: enterprise (your IP + MCP IP only) or public (0.0.0.0-255.255.255.255)? (enterprise|public)",
                            "enterprise",
                            input_fn=input_fn,
                        ).strip().lower()
                        firewall_mode = "public" if fw_raw.startswith("p") else "enterprise"
                        client_ip = ""
                        if firewall_mode == "enterprise":
                            from .cloud_provisioner import _detect_public_ip

                            detected_ip = _detect_public_ip() if not dry_run else ""
                            client_ip = _ask(
                                "Local/gateway public IP to allow for DB seeding",
                                detected_ip or "",
                                input_fn=input_fn,
                            ).strip()
                        state["firewall_mode"] = firewall_mode
                        state["client_ip"] = client_ip
                        emit(f"  Provisioning PostgreSQL & secret store on {cloud.upper()} (firewall: {firewall_mode})...")
                        prov = af.provision_cloud_database(
                            cloud,
                            server_name=srv_name,
                            database_name=SAMPLE_DOMAINS[selected_domains[0]]["default_db"],
                            admin_user=pg_user,
                            admin_password=user_pwd or None,
                            region=region,
                            resource_group=azure_rg or None,
                            project_id=gcp_project or None,
                            firewall_mode=firewall_mode,
                            client_ip=client_ip or None,
                            dry_run=dry_run,
                            progress_fn=emit,
                            confirm_fn=lambda q: _ask(q, "y", input_fn=input_fn).lower().startswith("y"),
                            sku_prompt_fn=lambda r: _ask(
                                f"Enter an Azure PostgreSQL SKU available in '{r}' (e.g. Standard_B2s, Standard_D2ds_v4) or blank to cancel",
                                "",
                                input_fn=input_fn,
                            ),
                        )
                        provisioned_by_af = True
                        cloud_server_name = prov["server_name"]
                        state["db_sku"] = prov.get("sku", "")
                        pg_host = prov["host"]
                        pg_port = prov["port"]
                        pg_raw_password = prov["password"]
                        keyvault_url = prov["keyvault_url"]
                        pg_password_secret = prov["password_secret"]
                        emit(
                            f"\n  [Cloud Setup Summary ({cloud.upper()})]\n"
                            f"    Instance Host : {pg_host}:{pg_port}\n"
                            f"    Admin User    : {pg_user}\n"
                            f"    Secret Stored : {keyvault_url} (secret: {pg_password_secret})\n"
                            f"    Status        : {prov['status']}\n"
                        )
                    else:
                        has_pg = True

                if has_pg:
                    pg_host = _ask("PostgreSQL Host", "localhost" if env_mode == "local" else "your-pg-server.postgres.database.azure.com", input_fn=input_fn)
                    pg_port = int(_ask("PostgreSQL Port", "5432", input_fn=input_fn))
                    pg_user = _ask("PostgreSQL Username", pg_user, input_fn=input_fn)
                    if env_mode == "local":
                        pg_sslmode = "disable"
                    else:
                        pg_sslmode = _normalize_sslmode(_ask("PostgreSQL sslmode (require|prefer|disable)", pg_sslmode, input_fn=input_fn), pg_sslmode)
                    if env_mode == "cloud":
                        emit("\n" + keyvault_setup_instructions(cloud) + "\n")
                        keyvault_url = _ask("Key Vault / Secret Manager URI (leave blank to use password)", "", input_fn=input_fn)
                        if keyvault_url:
                            pg_password_secret = _ask("Secret name for PostgreSQL password", "pg-password", input_fn=input_fn)
                    if not (keyvault_url and pg_password_secret):
                        pg_raw_password = _ask_secret("PostgreSQL Password", os.environ.get("PG_PASSWORD", ""), input_fn=input_fn)

                seed_now = _ask("Seed selected sample database(s) in PostgreSQL now? (y/n)", "y", input_fn=input_fn).lower().startswith("y")
                if seed_now:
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

                for dom in selected_domains:
                    db_name = SAMPLE_DOMAINS[dom]["default_db"]
                    props = {"host": pg_host, "port": pg_port, "database": db_name, "user": pg_user, "sslmode": pg_sslmode}
                    if not (keyvault_url and pg_password_secret):
                        props["password"] = pg_raw_password
                    registered_sources.append({
                        "id": f"{dom.replace('-', '_')}_pg",
                        "type": "postgresql",
                        "properties": props,
                        "keyvault_url": keyvault_url,
                        "password_secret": pg_password_secret,
                    })

            state.update({
                "selected_domains": selected_domains,
                "seeded_dbs": seeded_dbs,
                "registered_sources": registered_sources,
                "keyvault_url": keyvault_url,
                "provisioned_by_agentfrontier": provisioned_by_af,
                "cloud_server_name": cloud_server_name,
                "completed_step": 1,
            })
            _save_state(agent_path, state)

        selected_domains = state.get("selected_domains", [])
        seeded_dbs = state.get("seeded_dbs", [])
        registered_sources = state.get("registered_sources", [])
        keyvault_url = state.get("keyvault_url", "")

        # --- STEP 2: AI Model, Agent Specification & Governance (follows env_mode strictly) ---
        if int(state.get("completed_step", 0)) < 2 and recreate_saved:
            emit("\n=== STEP 2: AI Model, Agent Specification & Governance (saved project config) ===")
            saved_spec = json.loads((agent_path / "agent.spec.json").read_text(encoding="utf-8"))
            llm_cfg = saved_spec.get("llm") or {}
            llm_model = str(llm_cfg.get("model") or CLOUD_DEFAULTS.get(cloud, {}).get("llm_model") or "gpt-4.1-mini")
            task_spec = str(saved_spec.get("description") or f"Analyze {', '.join(selected_domains)} data.")
            agent_type = str(saved_spec.get("agent_type") or "conversational")
            auth_mode = str((saved_spec.get("agent_auth") or {}).get("provider") or "entra")
            emit(f"  Saved Step 2 Info: Model={llm_model} | Type={agent_type} | Auth={auth_mode} | Spec={task_spec[:60]}")
            if _ask("Continue Step 2 with this saved config? (y/n)", "y", input_fn=input_fn).lower().startswith("y"):
                cfg_file = agent_path / "config.json"
                if cfg_file.exists():
                    try:
                        cfg_obj = json.loads(cfg_file.read_text(encoding="utf-8"))
                        cfg_obj["data_sources"] = []
                        cfg_file.write_text(json.dumps(cfg_obj, indent=2), encoding="utf-8")
                    except Exception:
                        pass
                for src in registered_sources:
                    add_datasource_from_config(
                        agent_dir,
                        source_type=src["type"],
                        source_id=src["id"],
                        properties=src["properties"],
                        keyvault_url=src.get("keyvault_url") or keyvault_url or None,
                        password_secret=src.get("password_secret") or None,
                    )
                emit(
                    render_architecture_diagram(
                        agent_name=agent_name,
                        agent_type=agent_type,
                        auth_mode=auth_mode,
                        platform=platform,
                        orchestration=saved_spec.get("orchestration") or {"mode": str(saved_spec.get("mode") or "single"), "agents": ["primary_analyst"]},
                        governance_info=saved_spec.get("governance") or {"rules_count": 1},
                        datasources=registered_sources,
                        keyvault_url=keyvault_url,
                    )
                )
                state.update({
                    "model": llm_model,
                    "recreate_from_saved": False,
                    "completed_step": 2,
                })
                _save_state(agent_path, state)
            else:
                recreate_saved = False
        elif int(state.get("completed_step", 0)) >= 2:
            emit("\n=== STEP 2: AI Model, Agent Specification & Governance ===")
            emit("  -> Step 2 already completed (spec & governance ready); moving to Step 3.")

        if int(state.get("completed_step", 0)) < 2:
            if env_mode == "cloud":
                c_def = CLOUD_DEFAULTS[cloud]
                llm_provider = c_def["llm_provider"]
                llm_model = _ask(f"Cloud AI Model Name ({cloud.upper()})", c_def["llm_model"], input_fn=input_fn)
                auto_model_dep = _ask(f"Deploy/enable model '{llm_model}' on {cloud.upper()} automatically? (y/n)", "n", input_fn=input_fn).lower().startswith("y")
                if auto_model_dep:
                    m_res = af.deploy_cloud_model(
                        cloud,
                        model_name=llm_model,
                        region=region,
                        resource_group=azure_rg or None,
                        project_id=gcp_project or None,
                        endpoint=deploy_endpoint or None,
                    )
                    emit(f"  -> Model '{m_res['model']}' status: {m_res['status']}")
            else:
                llm_provider = _ask("Local / API-key LLM provider (mock|openai|claude|gemini)", "mock", input_fn=input_fn)
                default_m = "mock-analyst" if llm_provider == "mock" else ("gpt-4o-mini" if llm_provider == "openai" else ("gemini-2.5-flash" if llm_provider == "gemini" else "claude-3-5-sonnet-20241022"))
                llm_model = _ask("LLM model name", default_m, input_fn=input_fn)
                if llm_provider.lower() != "mock":
                    env_map = {"openai": "OPENAI_API_KEY", "claude": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY"}
                    env_var = env_map.get(llm_provider.lower(), "AGENTFRONTIER_LLM_API_KEY")
                    llm_key = _ask_secret(f"{llm_provider.upper()} API Key ({env_var})", os.environ.get(env_var, ""), input_fn=input_fn)
                    if llm_key:
                        os.environ[env_var] = llm_key
                        state["llm_api_key_env"] = env_var
                        env_file = agent_path / ".env"
                        existing_lines = [ln for ln in env_file.read_text(encoding="utf-8").splitlines() if ln.strip() and not ln.startswith(f"{env_var}=")] if env_file.exists() else []
                        existing_lines.append(f"{env_var}={llm_key}")
                        env_file.write_text("\n".join(existing_lines) + "\n", encoding="utf-8")

            task_spec = _ask(
                "What do you want your agent to do with this data?",
                f"Analyze {', '.join(selected_domains) or (registered_sources[0]['id'] if registered_sources else 'enterprise')} data, detect risks, and answer questions.",
                input_fn=input_fn,
            )
            agent_type = _ask("Agent type (conversational|autonomous)", "conversational", input_fn=input_fn)
            if env_mode == "local":
                auth_mode = "none"
            else:
                auth_mode = _ask("Agent auth mode (entra|oauth2|api_key|none)", "entra" if cloud == "azure" else "oauth2", input_fn=input_fn)

            repo_default_policy = Path(__file__).resolve().parents[3] / "sampleagents" / "default_banking_policy.json"
            default_pol_str = str(repo_default_policy) if repo_default_policy.exists() else ""
            gov_input = _ask("Governance policy JSON file or endpoint URL (blank for built-in default)", default_pol_str, input_fn=input_fn)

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

            for src in registered_sources:
                add_datasource_from_config(
                    agent_dir,
                    source_type=src["type"],
                    source_id=src["id"],
                    properties=src["properties"],
                    keyvault_url=src.get("keyvault_url") or None,
                    password_secret=src.get("password_secret") or None,
                )

            orch_res = analyze_task_and_orchestrate(agent_dir, task_text=task_spec)

            if gov_input:
                if gov_input.startswith(("http://", "https://")):
                    gov_res = add_governance(agent_dir, policy_endpoint=gov_input)
                else:
                    gov_res = add_governance(agent_dir, policy_file=gov_input)
            else:
                default_pol_path = agent_path / "policy.json"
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
            state.update({
                "orchestration": orch_res,
                "governance": gov_res,
                "completed_step": 2,
            })
            _save_state(agent_path, state)

        orch_res = state.get("orchestration", {})
        gov_res = state.get("governance", {})

        # --- STEP 3: Unified Deployment via AgentFrontier SDK ---
        emit("=== STEP 3: Deployment (powered by AgentFrontier SDK) ===")
        deploy_out: dict[str, Any] = state.get("deployment", {})
        if env_mode == "local":
            trigger = _ask("Deploy locally (local MCP service + local web app)? (y/n)", "y", input_fn=input_fn)
            if trigger.lower().startswith("y"):
                start_mcp = _ask("Start local MCP service & Web App in background now? (y/n)", "y", input_fn=input_fn).lower().startswith("y")
                emit("  -> Configuring local MCP service & generating conversational web app...")
                deploy_out = af.deploy_local_webapp(agent_dir, start_mcp=start_mcp, start_webapp=start_mcp)
                dep_dir = agent_path / "deployments"
                dep_dir.mkdir(parents=True, exist_ok=True)
                res_file = dep_dir / "deployment_result.json"
                res_file.write_text(json.dumps(deploy_out, indent=2), encoding="utf-8")
                emit(
                    "\n======================================================================\n"
                    "  Local Deployment Summary\n"
                    "======================================================================\n"
                    f"  Agent         : {agent_name}\n"
                    f"  Mode          : {deploy_out.get('platform')}\n"
                    f"  Project Dir   : {deploy_out.get('project_dir', agent_path.resolve())}\n"
                    f"  Web App File  : {deploy_out.get('webapp_file')}\n"
                    f"  Web App URL   : {deploy_out.get('webapp_url')}\n"
                    f"  Web App Health: {deploy_out.get('webapp_health', 'not_started')} (PID: {deploy_out.get('webapp_pid') or '-'})\n"
                    f"  Start Web App : {deploy_out.get('webapp_start_cmd')}\n"
                    f"  Stop Web App  : {deploy_out.get('webapp_stop_cmd', 'Press Ctrl+C in the web app terminal')}\n"
                    f"  Local MCP URL : {deploy_out.get('mcp_url')}\n"
                    f"  MCP Health    : {deploy_out.get('mcp_health', 'not_started')} ({deploy_out.get('mcp_health_url', '')})\n"
                    f"  Start MCP     : {deploy_out.get('mcp_start_cmd')}\n"
                    f"  Stop MCP      : {deploy_out.get('mcp_stop_cmd')}\n"
                    f"  MCP Status    : {deploy_out.get('mcp_status_cmd')}\n"
                    f"  Result JSON   : {res_file}\n"
                    f"  Generated By  : AgentFrontier™ v{af_version} (DevFrontierAI)\n"
                    f"  Website       : https://devfrontierai.com\n"
                    f"  GitHub        : https://github.com/devfrontierai/AgentFrontier\n"
                    "  Disclaimer    : Local developer agent for testing & evaluation. AI-generated SQL/responses\n"
                    "                  may be inaccurate — verify outputs and governance policies before production use.\n"
                    f"  Time Elapsed  : {_fmt_elapsed(time.monotonic() - wizard_t0)}\n"
                    "======================================================================"
                )
                from .cloud_provisioner import estimate_monthly_cost

                _local_prov = ""
                if (agent_path / "agent.spec.json").exists():
                    try:
                        _local_prov = str((json.loads((agent_path / "agent.spec.json").read_text(encoding="utf-8")).get("llm") or {}).get("provider") or "")
                    except Exception:
                        pass
                cost = estimate_monthly_cost(
                    "local",
                    model=str(state.get("model") or ""),
                    llm_provider=_local_prov,
                    provisioned_db=False,
                    has_cloud_mcp=False,
                )
                emit("\n  Estimated Monthly Running Cost (USD/month, estimate only):")
                for item in cost["items"]:
                    emit(f"    - {item['component']:<48} ${item['min_usd']:>5.2f} - ${item['max_usd']:>5.2f}/mo  ({item['note']})")
                emit(f"    -> Estimated Total: ${cost['total_min_usd']:.2f} - ${cost['total_max_usd']:.2f}/mo\n")
                state.update({"deployment": deploy_out, "completed_step": 3})
                _save_state(agent_path, state)
        else:
            trigger = _ask(f"Deploy to {cloud.upper()} ({platform}) now? (y/n)", "y", input_fn=input_fn)
            if trigger.lower().startswith("y"):
                if cloud == "gcp" and not gcp_project:
                    kv_parts = [p for p in str(keyvault_url).split("/") if p]
                    inferred_gcp = kv_parts[1] if len(kv_parts) >= 2 and kv_parts[0] == "projects" else "devfrontierai"
                    gcp_project = _ask("Google Cloud Project ID", inferred_gcp, input_fn=input_fn)
                    region = region or "us-central1"
                    deploy_endpoint = deploy_endpoint or f"https://{region}-aiplatform.googleapis.com"
                deploy_env = _ask("Deployment environment (dev|staging|prod)", "prod", input_fn=input_fn)
                api_key = ""
                if not dry_run and cloud == "azure":
                    import socket
                    from urllib.parse import urlparse, urlunparse
                    ep_parsed = urlparse(deploy_endpoint or "")
                    ep_host = ep_parsed.hostname or ""
                    dns_ok = False
                    if ep_host and "<" not in ep_host:
                        try:
                            socket.getaddrinfo(ep_host, 443)
                            dns_ok = True
                        except OSError:
                            dns_ok = False
                    if not dns_ok:
                        discovered_base = ""
                        if azure_rg:
                            az_cli = shutil.which("az") or shutil.which("az.cmd") or shutil.which("az.CMD")
                            if az_cli:
                                try:
                                    ep_proc = subprocess.run(
                                        [az_cli, "cognitiveservices", "account", "list", "-g", azure_rg, "--query", "[?kind=='AIServices'].properties.endpoint | [0]", "-o", "tsv"],
                                        capture_output=True, text=True, timeout=15,
                                    )
                                    if ep_proc.returncode == 0 and (ep_proc.stdout or "").strip():
                                        discovered_base = ep_proc.stdout.strip()
                                except Exception:
                                    pass
                        if discovered_base:
                            base_p = urlparse(discovered_base)
                            fixed_ep = urlunparse((base_p.scheme or "https", base_p.netloc, ep_parsed.path or "/api/projects/default", "", "", ""))
                            emit(f"  -> Foundry host '{ep_host}' not resolvable; using discovered Foundry endpoint: {fixed_ep}")
                            deploy_endpoint = fixed_ep
                        else:
                            deploy_endpoint = _ask("Foundry endpoint hostname did not resolve. Enter valid Microsoft Foundry Project Endpoint", deploy_endpoint, input_fn=input_fn)
                    api_key = _ask_secret("Foundry API Key (blank to use 'az login' Entra ID token)", os.environ.get("AZURE_FOUNDRY_API_KEY", ""), input_fn=input_fn)
                cae_name = str(state.get("containerapp_env") or "")
                cae_rg = str(state.get("containerapp_env_rg") or "")
                if not dry_run and cloud == "azure" and not cae_name:
                    az_cli = shutil.which("az") or shutil.which("az.cmd") or shutil.which("az.CMD")
                    if az_cli:
                        try:
                            from .mcp_deploy import list_azure_containerapp_envs

                            envs = list_azure_containerapp_envs(az_cli)
                            if envs:
                                emit("\n  Existing Azure Container Apps Environments in subscription:")
                                for idx, e in enumerate(envs, 1):
                                    emit(f"    {idx}. {e['name']}  (rg: {e.get('rg')}, location: {e.get('location')})")
                                pick = _ask(
                                    "Select Container Apps Environment # to reuse, or 'new' to create one",
                                    "1",
                                    input_fn=input_fn,
                                ).strip()
                                if pick.isdigit() and 1 <= int(pick) <= len(envs):
                                    chosen = envs[int(pick) - 1]
                                    cae_name = chosen["name"]
                                    cae_rg = chosen.get("rg") or ""
                                    state["containerapp_env"] = cae_name
                                    state["containerapp_env_rg"] = cae_rg
                                    _save_state(agent_path, state)
                                    emit(f"  -> Reusing Container Apps Environment '{cae_name}' in '{cae_rg}'.")
                        except Exception:
                            pass
                dep = deploy_from_spec(
                    agent_dir,
                    platform=platform,
                    environment=deploy_env,
                    endpoint=deploy_endpoint,
                    api_key=api_key or None,
                    keyvault_url=keyvault_url or None,
                    azure_resource_group=azure_rg or None,
                    containerapp_env=cae_name or None,
                    containerapp_env_rg=cae_rg or None,
                    gcp_project=gcp_project or None,
                    location=region or None,
                    auto_mcp=True,
                    dry_run=dry_run,
                    progress_fn=emit,
                )
                deploy_out = dep.to_dict()
                deploy_out["portal_url"] = dep.metadata.get("portal_url", "")
                outbound_ips = list((dep.metadata.get("dedicated_mcp") or {}).get("outbound_ips") or [])
                fw_mode_used = str(state.get("firewall_mode") or "enterprise")
                srv_for_fw = str(state.get("cloud_server_name") or "")
                is_af_prov = bool(state.get("provisioned_by_agentfrontier", False))
                if not dry_run and fw_mode_used == "enterprise" and outbound_ips:
                    if srv_for_fw and is_af_prov:
                        from .cloud_provisioner import allow_mcp_ips_on_cloud_db

                        allow_mcp_ips_on_cloud_db(
                            cloud,
                            server_name=srv_for_fw,
                            outbound_ips=outbound_ips,
                            resource_group=azure_rg or None,
                            project_id=gcp_project or None,
                            progress_fn=emit,
                        )
                    else:
                        emit(f"  [Enterprise Firewall] Allow these MCP Container App outbound IP(s) on your database firewall: {', '.join(outbound_ips)}")
                res_file = agent_path / "deployments" / "deployment_result.json"
                emit(
                    "\n======================================================================\n"
                    "  Deployment Summary\n"
                    "======================================================================\n"
                    f"  Agent         : {agent_name}\n"
                    f"  Status        : {deploy_out.get('status')} ({deploy_out.get('mode')})\n"
                    f"  Deployment ID : {deploy_out.get('deployment_id')}\n"
                    f"  Platform      : {deploy_out.get('platform')} ({cloud.upper()})\n"
                    f"  Endpoint      : {deploy_out.get('endpoint')}\n"
                    f"  Console URL   : {deploy_out.get('portal_url')}\n"
                    f"  How to Test   : python \"{agent_path / 'run.py'}\"\n"
                    f"  Result JSON   : {res_file}\n"
                    f"  Generated By  : AgentFrontier™ v{af_version} (DevFrontierAI)\n"
                    f"  Website       : https://devfrontierai.com\n"
                    f"  GitHub        : https://github.com/devfrontierai/AgentFrontier\n"
                    "  Disclaimer    : Local developer agent for testing & evaluation. AI-generated SQL/responses\n"
                    "                  may be inaccurate — verify outputs and governance policies before production use.\n"
                    f"  Time Elapsed  : {_fmt_elapsed(time.monotonic() - wizard_t0)}\n"
                    "======================================================================"
                )
                from .cloud_provisioner import estimate_monthly_cost

                _local_prov = ""
                if (agent_path / "agent.spec.json").exists():
                    try:
                        _local_prov = str((json.loads((agent_path / "agent.spec.json").read_text(encoding="utf-8")).get("llm") or {}).get("provider") or "")
                    except Exception:
                        pass
                cost = estimate_monthly_cost(
                    "local",
                    model=str(state.get("model") or ""),
                    llm_provider=_local_prov,
                    provisioned_db=False,
                    has_cloud_mcp=False,
                )
                emit("\n  Estimated Monthly Running Cost (USD/month, estimate only):")
                for item in cost["items"]:
                    emit(f"    - {item['component']:<48} ${item['min_usd']:>5.2f} - ${item['max_usd']:>5.2f}/mo  ({item['note']})")
                emit(f"    -> Estimated Total: ${cost['total_min_usd']:.2f} - ${cost['total_max_usd']:.2f}/mo\n")
                state.update({
                    "gcp_project": gcp_project,
                    "region": region,
                    "deploy_endpoint": deploy_endpoint,
                    "deployment": deploy_out,
                    "completed_step": 3,
                })
                _save_state(agent_path, state)

        return {
            "env_mode": env_mode,
            "cloud": cloud if env_mode == "cloud" else "local",
            "agent_dir": str(agent_path.resolve()),
            "agent_name": agent_name,
            "selected_domains": selected_domains,
            "seeded_dbs": seeded_dbs,
            "orchestration": orch_res,
            "governance": gov_res,
            "deployment": deploy_out,
        }
    except _WizardGracefulExit:
        return _handle_graceful_exit()
    except KeyboardInterrupt:
        reader = input_fn or (lambda p: input(p))
        if _confirm_ctrl_c_exit(reader):
            return _handle_graceful_exit()
        if agent_path is not None and state:
            _save_state(agent_path, state)
        emit('\n  -> State saved. Re-run Resume to continue cleanly.')
        return {'interrupted': True, 'agent_dir': str(agent_path.resolve()) if agent_path is not None else '', 'completed_step': int(state.get('completed_step', 0)) if state else 0}
