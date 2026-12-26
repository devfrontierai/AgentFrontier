"""The CLI: same commands, options and JSON output shapes as the Java CLI."""

from __future__ import annotations

import json
import sqlite3

import pytest

from agentfrontier.cli import main


@pytest.fixture()
def sqlite_conn(tmp_path):
    db = tmp_path / "shop.db"
    con = sqlite3.connect(db)
    con.executescript("create table customers (id integer primary key, name text not null);"
                      "insert into customers values (1, 'Ann'), (2, 'Bob'), (3, 'Cy');"
                      "create view names as select name from customers;")
    con.close()
    f = tmp_path / "conn.json"
    f.write_text(json.dumps({"id": "cli-sqlite", "type": "sqlite", "properties": {"path": str(db)}}), encoding="utf-8")
    return f


def run(capsys, *args: str) -> tuple[int, str, str]:
    code = main(list(args))
    out, err = capsys.readouterr()
    return code, out, err


def test_help_and_usage(capsys):
    assert run(capsys)[0] == 2
    code, out, _ = run(capsys, "--help")
    assert code == 0 and "Usage: agentfrontier" in out
    code, _, err = run(capsys, "nope")
    assert code == 2 and "unknown command" in err
    code, _, err = run(capsys, "describe")
    assert code == 2 and "missing type" in err


def test_definitions_and_describe(capsys):
    code, out, _ = run(capsys, "definitions")
    defs = json.loads(out)
    assert code == 0 and {"postgresql", "sqlite", "local_files"} <= {d["id"] for d in defs}
    assert out.startswith('[ {\n  "id" : ')
    code, out, _ = run(capsys, "describe", "postgres")
    d = json.loads(out)
    assert d["id"] == "postgresql" and d["operations"]["fields"] == "field @ datasets"
    assert d["auth"][0]["fields"] == ["username", "password (secret)"]


def test_validate(capsys, sqlite_conn, tmp_path):
    code, out, _ = run(capsys, "validate")
    assert code == 0 and json.loads(out) == {"ok": True, "problems": []}
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"type": "oracle", "auth": {"method": "username_password", "username": "x"}}))
    code, out, _ = run(capsys, "validate", str(sqlite_conn), str(bad))
    r = json.loads(out)
    assert code == 1 and not r["ok"] and any("service" in p for p in r["problems"])


def test_test_extract_query_sample(capsys, sqlite_conn, tmp_path):
    code, out, _ = run(capsys, "test", str(sqlite_conn))
    t = json.loads(out)
    assert code == 0 and t["ok"] and t["definition"] == "sqlite" and t["details"]["tables"] == 1
    assert list(t) == ["ok", "message", "definition", "product", "version", "variant", "latencyMs", "details"]

    target = tmp_path / "out"
    code, out, err = run(capsys, "extract", str(sqlite_conn), "--sink", "jsonl:" + str(target), "--drivers", "x")
    report = json.loads(out)
    assert code == 0 and report["status"] == "SUCCEEDED" and report["counts"]["dataset"] == 2
    assert "--drivers is used by the Java edition only" in err
    lines = (target / "dataset.jsonl").read_text(encoding="utf-8").splitlines()
    assert lines[0] == '{"entity":"dataset","source":"cli-sqlite","name":"customers","type":"table"}'
    assert json.loads((target / "run.json").read_text(encoding="utf-8"))["report"]["status"] == "SUCCEEDED"

    code, out, _ = run(capsys, "query", str(sqlite_conn), "select id, name from customers order by id", "--max-rows",
                       "2")
    q = json.loads(out)
    assert code == 0 and q["rows"] == [[1, "Ann"], [2, "Bob"]] and q["truncated"] is True
    assert q["columns"][0] == {"name": "id", "typeName": "INTEGER", "category": "NUMBER"}
    code, _, err = run(capsys, "query", str(sqlite_conn), "delete from customers")
    assert code == 1 and err.startswith("QUERY_REJECTED")

    code, out, _ = run(capsys, "sample", str(sqlite_conn), "customers", "--limit", "1")
    assert code == 0 and json.loads(out) == [{"id": 1, "name": "Ann"}]


def test_extract_to_console(capsys, sqlite_conn):
    code, out, err = run(capsys, "extract", str(sqlite_conn))
    assert code == 0
    recs = [json.loads(x) for x in out.splitlines()]
    assert {r["entity"] for r in recs} >= {"source", "dataset", "field"}
    assert json.loads(err.strip().splitlines()[-1])["status"] == "SUCCEEDED"


def test_wizard_google_cloud_deployment(tmp_path, monkeypatch):
    import io
    from agentfrontier.agents.wizard import run_agent_wizard

    monkeypatch.setattr(
        "agentfrontier.sdk.AgentFrontier.build_knowledge_graphs",
        lambda self, sources: {"sources": [s.id for s in sources]},
    )

    agent_dir = tmp_path / "gcp-banking-agent"
    answers = iter([
        "gcp-banking-agent",  # agent project name (first)
        str(agent_dir),       # project dir (first)
        "cloud",              # env_mode (asked once)
        "gcp",                # cloud (asked once)
        "us-central1",        # region
        "my-gcp-project",     # gcp_project
        "https://us-central1-aiplatform.googleapis.com",  # Vertex endpoint
        "sample",             # sample datasource
        "1",                  # banking-credit-card
        "y",                  # already has PostgreSQL
        "localhost",          # host
        "5432",               # port
        "postgres",           # user
        "prefer",             # sslmode
        "",                   # no secret URI
        "secret-pass",        # password
        "n",                  # skip actual DB seeding in unit test
        "gemini-2.5-flash",   # cloud model name (follows cloud mode automatically!)
        "n",                  # skip remote model deploy in unit test
        "Analyze card default risks",  # task spec
        "conversational",     # agent type
        "oauth2",             # auth mode
        "",                   # default policy
        "y",                  # deploy now
        "prod",               # env
    ])
    buf = io.StringIO()
    res = run_agent_wizard(input_fn=lambda _p: next(answers), output_stream=buf, projects_root=tmp_path, dry_run=True)
    dep = res["deployment"]
    assert dep["platform"] == "google_adk"
    assert dep["status"] == "deployed"
    assert dep["metadata"]["gcp_project"] == "my-gcp-project"
    assert dep["metadata"]["location"] == "us-central1"
    assert "my-gcp-project" in dep["portal_url"]
    spec = json.loads((agent_dir / "agent.spec.json").read_text(encoding="utf-8"))
    assert spec["llm"]["provider"] == "gemini"
    assert spec["llm"]["model"] == "gemini-2.5-flash"


def test_google_cloud_deployer_validation(tmp_path, monkeypatch):
    import pytest
    from agentfrontier.agents.deploy import DeploymentConfig, GoogleCloudDeployer
    from agentfrontier.agents.factory import AgentSpec
    from agentfrontier.errors import AgentFrontierError

    deployer = GoogleCloudDeployer()
    spec = AgentSpec(name="gcp-test", role="Analyst", instructions="Analyze data", platform="google_cloud")

    with pytest.raises(AgentFrontierError, match="https://") as exc_cfg:
        deployer.deploy([spec], None, DeploymentConfig(
            platform="google_cloud",
            project_name="gcp-proj",
            endpoint="http://insecure.example.com",
            output_dir=tmp_path,
            dry_run=True,
        ))
    assert exc_cfg.value.code == "INVALID_CONFIG"

    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_APPLICATION_CREDENTIALS", raising=False)
    monkeypatch.setattr(deployer, "_find_gcloud", lambda: None)
    with pytest.raises(AgentFrontierError, match="Google Cloud") as exc_auth:
        deployer.deploy([spec], None, DeploymentConfig(
            platform="google_cloud",
            project_name="gcp-proj",
            endpoint="https://us-central1-aiplatform.googleapis.com",
            output_dir=tmp_path,
            dry_run=False,
        ))
    assert exc_auth.value.code == "AUTH_FAILED"


def test_wizard_local_webapp_and_own_datasource(tmp_path, monkeypatch):
    import io
    from agentfrontier.agents.wizard import run_agent_wizard

    monkeypatch.setattr(
        "agentfrontier.sdk.AgentFrontier.build_knowledge_graphs",
        lambda self, sources: {"sources": [s.id for s in sources]},
    )

    agent_dir = tmp_path / "local-sqlite-agent"
    answers = iter([
        "local-sqlite-agent", # agent project name (first)
        str(agent_dir),       # project dir (first)
        "local",              # env_mode -> local (strictly local!)
        "own",                # own datasource
        "sqlite",             # datasource type
        "local_sqlite",       # logical source ID
        str(tmp_path / "app.db"),  # sqlite path
        "mock",               # local provider (no re-asking cloud vs local!)
        "mock-analyst",       # model
        "Answer questions on local SQLite DB",
        "conversational",
        "",                   # default policy
        "y",                  # deploy locally
        "n",                  # do not spawn background MCP daemon in unit test
    ])
    buf = io.StringIO()
    res = run_agent_wizard(input_fn=lambda _p: next(answers), output_stream=buf, projects_root=tmp_path)
    assert res["env_mode"] == "local"
    assert res["deployment"]["platform"] == "local_webapp"
    assert (agent_dir / "webapp.py").exists()


def test_gcp_provision_cloud_database_idempotent(monkeypatch):
    from agentfrontier.agents import cloud_provisioner as cp

    calls = []
    monkeypatch.setattr(cp, "_find_cli", lambda name: "gcloud")

    def fake_try(cmd):
        calls.append(("try", cmd))
        if cmd[1:4] == ["sql", "instances", "describe"]:
            return 0, json.dumps({"ipAddresses": [{"type": "PRIMARY", "ipAddress": "34.120.10.55"}]}), ""
        if cmd[1:4] == ["sql", "users", "set-password"]:
            return 0, "", ""
        if cmd[1:3] == ["secrets", "describe"]:
            return 0, "{}", ""
        return 1, "", "unexpected"

    def fake_run(cmd, *, input_text=None):
        calls.append(("run", cmd))
        return ""

    monkeypatch.setattr(cp, "_try_cli", fake_try)
    monkeypatch.setattr(cp, "_run_cli", fake_run)

    logs = []
    monkeypatch.setattr(cp, "_detect_public_ip", lambda: "203.0.113.10")
    res = cp.provision_cloud_database(
        "gcp",
        server_name="af-pg-banking",
        database_name="banking_credit_card",
        admin_user="pgadmin",
        admin_password="my-chosen-password",
        project_id="devfrontierai",
        region="us-central1",
        dry_run=False,
        progress_fn=logs.append,
    )
    assert res["host"] == "34.120.10.55"
    assert res["password"] == "my-chosen-password"
    assert not any(kind == "run" and "create" in cmd for kind, cmd in calls)
    assert any(kind == "run" and cmd[1:4] == ["secrets", "versions", "add"] for kind, cmd in calls)
    assert any("already configured in Secret Manager" in m for m in logs)
    assert any("Authorizing client IP '203.0.113.10/32'" in m for m in logs)


def test_gcp_and_aws_secret_resolver(monkeypatch):
    from agentfrontier.secrets import AzureKeyVaultSecretResolver

    monkeypatch.setattr("shutil.which", lambda name: name)
    monkeypatch.setattr(
        "subprocess.check_output",
        lambda cmd, **kw: "gcp-pg-secret" if cmd[0] == "gcloud" else "aws-pg-secret",
    )

    gcp_res = AzureKeyVaultSecretResolver("projects/devfrontierai/secrets/pg-password/versions/latest")
    assert gcp_res.resolve("pg-password") == "gcp-pg-secret"

    aws_res = AzureKeyVaultSecretResolver("arn:aws:secretsmanager:us-east-1:123456789012:secret:pg-password")
    assert aws_res.resolve("pg-password") == "aws-pg-secret"


def test_wizard_resume_from_saved_state(tmp_path, monkeypatch):
    import io
    from agentfrontier.agents.wizard import STATE_FILENAME, run_agent_wizard

    monkeypatch.setattr(
        "agentfrontier.sdk.AgentFrontier.build_knowledge_graphs",
        lambda self, sources: {"sources": [s.id for s in sources]},
    )

    proj_dir = tmp_path / "resume-banking-agent"
    proj_dir.mkdir(parents=True, exist_ok=True)
    (proj_dir / STATE_FILENAME).write_text(json.dumps({
        "agent_name": "resume-banking-agent",
        "agent_dir": str(proj_dir),
        "env_mode": "cloud",
        "cloud": "gcp",
        "platform": "google_cloud",
        "gcp_project": "devfrontierai",
        "region": "us-central1",
        "deploy_endpoint": "https://us-central1-aiplatform.googleapis.com",
        "completed_step": 1,
        "selected_domains": ["banking-loan"],
        "seeded_dbs": [],
        "registered_sources": [{
            "id": "banking_loan_pg",
            "type": "postgresql",
            "properties": {"host": "35.226.157.71", "port": 5432, "database": "banking_loan", "user": "pgadmin"},
            "keyvault_url": "projects/devfrontierai/secrets/pg-password/versions/latest",
            "password_secret": "pg-password",
        }],
        "keyvault_url": "projects/devfrontierai/secrets/pg-password/versions/latest",
    }), encoding="utf-8")

    # Resuming skips Pre-step & Step 1, jumps straight to Step 2 & Step 3!
    answers = iter([
        "resume-banking-agent",  # select existing project by name directly!
        "resume",             # action: resume
        "gemini-2.5-flash",   # Step 2: cloud model
        "n",                  # skip remote model deploy
        "Analyze loan risk",  # task spec
        "conversational",
        "oauth2",
        "",                   # default policy
        "y",                  # Step 3: deploy
        "prod",
    ])
    buf = io.StringIO()
    res = run_agent_wizard(input_fn=lambda _p: next(answers), output_stream=buf, projects_root=tmp_path, dry_run=True)
    out = buf.getvalue()
    assert "Existing Agent Projects:" in out
    assert "Resuming 'resume-banking-agent' from Step 2" in out
    assert res["deployment"]["platform"] == "google_adk"
    assert res["deployment"]["metadata"]["gcp_project"] == "devfrontierai"


def test_wizard_existing_project_inferred_state_and_delete(tmp_path):
    import io
    from agentfrontier.agents.templates import init_agent_project
    from agentfrontier.agents.wizard import STATE_FILENAME, _discover_existing_projects, run_agent_wizard

    legacy_dir = tmp_path / "legacy-gcp-agent"
    init_agent_project(legacy_dir, name="legacy-gcp-agent", description="Legacy", platform="google_cloud")
    assert not (legacy_dir / STATE_FILENAME).exists()

    discovered = _discover_existing_projects(tmp_path)
    assert len(discovered) == 1
    assert discovered[0]["cloud"] == "gcp"
    assert (legacy_dir / STATE_FILENAME).exists()

    answers = iter([
        "existing",           # choose existing
        "legacy-gcp-agent",   # pick by name
        "delete",             # delete it
        "y",                  # cleanup cloud resources
        "y",                  # delete local project folder -> wizard exits cleanly
    ])
    buf = io.StringIO()
    res = run_agent_wizard(input_fn=lambda _p: next(answers), output_stream=buf, projects_root=tmp_path, dry_run=True)
    assert not legacy_dir.exists()
    assert res["agent_name"] == "legacy-gcp-agent"
    assert res["deleted_local"] is True


def test_cleanup_sample_cloud_sql_and_preserve_own(tmp_path, monkeypatch):
    from agentfrontier.agents import cloud_provisioner as cp

    proj = tmp_path / "banking-loan-agent"
    (proj / "deployments").mkdir(parents=True)
    (proj / ".wizard_state.json").write_text(json.dumps({
        "agent_name": "banking-loan-agent",
        "cloud": "gcp",
        "platform": "google_cloud",
        "gcp_project": "devfrontierai",
        "region": "us-central1",
        "registered_sources": [{
            "id": "banking_loan_pg",
            "type": "postgresql",
            "properties": {"host": "35.226.157.71", "port": 5432, "database": "banking_loan_sample", "password": "${akv:pg-password}"},
        }],
    }), encoding="utf-8")

    monkeypatch.setattr(cp, "_find_cli", lambda name: "gcloud")
    deleted_cmds = []

    def fake_try(cmd):
        if cmd[1:4] == ["sql", "instances", "list"]:
            return 0, json.dumps([{"name": "af-pg-banking-lo", "ipAddresses": [{"ipAddress": "35.226.157.71"}]}]), ""
        deleted_cmds.append(cmd)
        return 0, "", ""

    monkeypatch.setattr(cp, "_try_cli", fake_try)
    prompts = []
    report = cp.cleanup_project_resources(
        proj,
        confirm_fn=lambda q: (prompts.append(q), True)[1],
        dry_run=False,
    )
    assert any("af-pg-banking-lo" in q and "pg-password" in q for q in prompts)
    assert report["database"]["deleted"] is True
    assert any(cmd[1:4] == ["sql", "instances", "delete"] and "af-pg-banking-lo" in cmd for cmd in deleted_cmds)
    assert any(cmd[1:3] == ["secrets", "delete"] and "pg-password" in cmd for cmd in deleted_cmds)
    updated_state = json.loads((proj / ".wizard_state.json").read_text(encoding="utf-8"))
    assert updated_state["completed_step"] == 0
    assert updated_state["registered_sources"] == []
    assert "deployment" not in updated_state

    # User-owned datasource ('ds_choice' == 'own') must still be preserved
    own_proj = tmp_path / "own-db-agent"
    own_proj.mkdir()
    (own_proj / ".wizard_state.json").write_text(json.dumps({
        "agent_name": "own-db-agent",
        "cloud": "gcp",
        "platform": "google_cloud",
        "gcp_project": "devfrontierai",
        "ds_choice": "own",
        "registered_sources": [{
            "id": "corp_pg",
            "type": "postgresql",
            "properties": {"host": "10.0.0.5", "port": 5432, "database": "corp_prod", "password": "${akv:pg-password}"},
        }],
    }), encoding="utf-8")
    own_report = cp.cleanup_project_resources(own_proj, confirm_fn=lambda _q: True, dry_run=False)
    assert own_report["database"]["skipped"] is True


def test_azure_provision_reuses_existing_resource_group_different_location(monkeypatch):
    from agentfrontier.agents import cloud_provisioner as cp

    monkeypatch.setattr(cp, "_find_cli", lambda name: "az")
    monkeypatch.setattr(cp.time, "sleep", lambda _s: None)
    run_cmds = []
    kv_secret_attempts = {"n": 0}

    def fake_try(cmd):
        if cmd[1:3] == ["group", "show"]:
            return 0, "eastus\n", ""
        if cmd[1:4] == ["postgres", "flexible-server", "list-skus"]:
            if "eastus" in cmd:
                return 0, "Standard_B1ms\n", ""
            return 0, "", ""
        if cmd[1:4] == ["postgres", "flexible-server", "create"]:
            run_cmds.append(cmd)
            loc_idx = cmd.index("--location") + 1
            srv_idx = cmd.index("--name") + 1
            if cmd[loc_idx] == "eastus2":
                return 1, "", "ERROR: (SkuNotAvailable) Specified SKU is not supported in this region."
            if cmd[srv_idx] == "af-pg-banking-lo":
                return 1, "", "ERROR: Specified server name is already used."
            return 0, "", ""
        if cmd[1:3] == ["keyvault", "create"]:
            run_cmds.append(cmd)
            return 0, "", ""
        if cmd[1:4] == ["keyvault", "secret", "set"]:
            kv_secret_attempts["n"] += 1
            if kv_secret_attempts["n"] == 1:
                return 1, "", "ERROR: (Forbidden) ForbiddenByRbac"
            run_cmds.append(cmd)
            return 0, "", ""
        if cmd[1:4] == ["ad", "signed-in-user", "show"]:
            return 0, "oid-123\n", ""
        if cmd[1:3] == ["keyvault", "show"] and "--query" in cmd:
            return 0, "/subscriptions/sub/resourceGroups/devfrontierai/providers/Microsoft.KeyVault/vaults/kv\n", ""
        if cmd[1:4] == ["role", "assignment", "create"]:
            run_cmds.append(cmd)
            return 0, "", ""
        return 1, "", "not found"

    def fake_run(cmd, *, input_text=None):
        run_cmds.append(cmd)
        return ""

    monkeypatch.setattr(cp, "_try_cli", fake_try)
    monkeypatch.setattr(cp, "_run_cli", fake_run)
    res = cp.provision_cloud_database(
        "azure",
        server_name="af-pg-banking-lo",
        database_name="banking_loan_sample",
        resource_group="devfrontierai",
        region="eastus2",
        admin_password="my-pw",
        dry_run=False,
        confirm_fn=lambda _q: True,
    )
    assert res["resource_group"] == "devfrontierai"
    assert res["region"] == "eastus"
    assert res["sku"] == "Standard_B1ms"
    assert res["server_name"].startswith("af-pg-banking-lo-")
    assert not any(cmd[1:3] == ["group", "create"] for cmd in run_cmds)
    assert any(cmd[1:4] == ["postgres", "flexible-server", "create"] and "Standard_B1ms" in cmd and "eastus" in cmd for cmd in run_cmds)

    az_cost = cp.estimate_monthly_cost("azure", model="gpt-4.1-mini", provisioned_db=True, db_sku="Standard_B1ms")
    gcp_cost = cp.estimate_monthly_cost("gcp", model="gemini-2.5-flash", provisioned_db=True)
    assert az_cost["total_max_usd"] > 0 and len(az_cost["items"]) >= 3
    assert gcp_cost["total_max_usd"] > 0 and len(gcp_cost["items"]) >= 3


def test_sdk_foundry_entra_project_managed_identity_connection(tmp_path, monkeypatch):
    from pathlib import Path
    from agentfrontier.agents import mcp_deploy as md

    bundle = tmp_path / "mcp_server"
    bundle.mkdir()
    monkeypatch.setattr(md, "_find_az", lambda: "az")
    captured_cmds = []
    conn_bodies = []

    def fake_run(cmd, *, capture_output=False, text=False, check=False, **kwargs):
        captured_cmds.append(cmd)
        if cmd[1:4] == ["account", "show", "--query"] and "tenantId" in cmd:
            return type("R", (), {"returncode": 0, "stdout": "tenant-123\n", "stderr": ""})()
        if cmd[1:4] == ["account", "show", "--query"] and "id" in cmd:
            return type("R", (), {"returncode": 0, "stdout": "sub-123\n", "stderr": ""})()
        if cmd[1:3] == ["containerapp", "up"]:
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        if cmd[1:3] == ["containerapp", "show"]:
            return type("R", (), {"returncode": 0, "stdout": "myagent-mcp.azurecontainerapps.io\n", "stderr": ""})()
        if cmd[1:3] == ["rest", "--method"] and "--body" in cmd:
            body_arg = cmd[cmd.index("--body") + 1]
            if body_arg.startswith("@"):
                conn_bodies.append(json.loads(Path(body_arg[1:]).read_text(encoding="utf-8")))
            return type("R", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(md.subprocess, "run", fake_run)
    res = md.deploy_dedicated_mcp_container_app(
        bundle,
        agent_name="myagent",
        resource_group="devfrontierai",
        foundry_endpoint="https://devfrontierai-eastus2.services.ai.azure.com/api/projects/myproj",
    )
    assert res["mcp_project_connection_id"] == "myagent-mcp-conn"
    up_cmd = next(c for c in captured_cmds if c[1:3] == ["containerapp", "up"])
    assert "MCP_AUTH_MODE=entra_id" in up_cmd
    assert "ENTRA_TENANT_ID=tenant-123" in up_cmd
    assert "ENTRA_AUDIENCE=https://ai.azure.com" in up_cmd
    assert conn_bodies and conn_bodies[0]["properties"]["authType"] == "ProjectManagedIdentity"
    assert conn_bodies[0]["properties"]["audience"] == "https://ai.azure.com"


def test_cleanup_microsoft_foundry_agent_names_list(tmp_path, monkeypatch):
    from agentfrontier.agents import cloud_provisioner as cp
    from agentfrontier.agents import deploy as dep_mod

    proj = tmp_path / "foundry-proj"
    (proj / "deployments").mkdir(parents=True)
    (proj / ".wizard_state.json").write_text(json.dumps({
        "agent_name": "foundry-proj",
        "cloud": "azure",
        "platform": "microsoft_foundry",
        "azure_rg": "devfrontierai",
        "deploy_endpoint": "https://devfrontierai-eastus2.services.ai.azure.com/api/projects/p1",
    }), encoding="utf-8")
    (proj / "deployments" / "deployment_result.json").write_text(json.dumps({
        "platform": "microsoft_foundry",
        "endpoint": "https://devfrontierai-eastus2.services.ai.azure.com/api/projects/p1",
        "agents": [{"remote_agent_id": "primary-analyst:3"}],
    }), encoding="utf-8")

    called = {}
    monkeypatch.setattr(dep_mod, "delete_foundry_agent", lambda *, endpoint, agent_names, **kw: (called.update({"endpoint": endpoint, "agent_names": agent_names}), [{"deleted": True}])[1])
    report = cp.cleanup_project_resources(proj, confirm_fn=lambda _q: True, dry_run=False)
    assert called["agent_names"] == ["primary-analyst"]
    assert report["remote_agent"]["deleted"] is True


def test_azure_mcp_cleanup_strict_order_no_random_and_reports_failures(tmp_path, monkeypatch):
    from agentfrontier.agents import mcp_deploy as md

    dep_dir = tmp_path / "deployments"
    dep_dir.mkdir()
    (dep_dir / ".af_provisioned.json").write_text(json.dumps({
        "storage_account": "afmcp1234",
        "container_registries": ["ca123acr"],
        "log_analytics_workspaces": ["ws-123"],
    }), encoding="utf-8")

    monkeypatch.setattr(md, "_find_az", lambda: "az")
    monkeypatch.setattr(md.time, "sleep", lambda _s: None)
    order = []

    def fake_run(cmd, **kwargs):
        if cmd[1:3] == ["account", "show"]:
            return type("R", (), {"returncode": 0, "stdout": "sub-1\n", "stderr": ""})()
        if cmd[1:3] == ["rest", "--method"]:
            order.append("foundry_conn")
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        if cmd[1:3] == ["containerapp", "delete"]:
            order.append("containerapp")
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        if cmd[1:4] == ["containerapp", "env", "show"]:
            return type("R", (), {"returncode": 0, "stdout": "{}", "stderr": ""})()
        if cmd[1:4] == ["containerapp", "env", "delete"]:
            order.append("containerapp_env")
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        if cmd[1:4] == ["storage", "account", "delete"]:
            order.append("storage")
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        if cmd[1:3] == ["acr", "delete"]:
            order.append("acr")
            return type("R", (), {"returncode": 1, "stdout": "", "stderr": "LockError"})()
        if cmd[1:5] == ["monitor", "log-analytics", "workspace", "delete"]:
            order.append("log_analytics")
            return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})()

    monkeypatch.setattr(md.subprocess, "run", fake_run)
    res = md.delete_dedicated_mcp_container_app(
        agent_name="myagent",
        resource_group="devfrontierai",
        deployments_dir=dep_dir,
        foundry_endpoint="https://devfrontierai-eastus2.services.ai.azure.com/api/projects/p1",
    )
    assert order[:5] == ["foundry_conn", "containerapp", "containerapp_env", "storage", "acr"]
    assert order[-1] == "log_analytics"
    assert res["failed_cleanups"] == [{"type": "container_registry", "name": "ca123acr", "error": "LockError"}]


def test_wizard_recreate_after_cleanup_skips_reasking(tmp_path):
    import io
    from agentfrontier.agents.templates import init_agent_project
    from agentfrontier.agents.wizard import STATE_FILENAME, run_agent_wizard

    proj = tmp_path / "cleaned-agent"
    init_agent_project(proj, name="cleaned-agent", description="Analyze banking_loan", platform="google_cloud", auth_mode="oauth2")
    (proj / STATE_FILENAME).write_text(json.dumps({
        "agent_name": "cleaned-agent",
        "agent_dir": str(proj),
        "env_mode": "local",
        "cloud": "gcp",
        "platform": "google_cloud",
        "selected_domains": ["banking-loan"],
        "completed_step": 0,
        "recreate_from_saved": True,
    }), encoding="utf-8")

    # Needs resume choice + 1 confirmation for Step 1 + 1 confirmation for Step 2 + deploy choice
    answers = iter(["existing", "1", "resume", "y", "y", "n"])
    buf = io.StringIO()
    res = run_agent_wizard(input_fn=lambda _p: next(answers), output_stream=buf, projects_root=tmp_path, dry_run=True)
    out = buf.getvalue()
    assert "STEP 1: Enterprise Data Source Setup (saved project config)" in out
    assert "STEP 2: AI Model, Agent Specification & Governance (saved project config)" in out
    saved = json.loads((proj / STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved["completed_step"] == 2
    assert saved["recreate_from_saved"] is False


def test_wizard_ctrl_c_asks_to_exit_and_saves_state(tmp_path):
    import io
    from agentfrontier.agents.wizard import STATE_FILENAME, run_agent_wizard

    proj_dir = tmp_path / "ctrlc-agent"
    # First Ctrl+C at Step 1 -> user answers 'n' (continues), second Ctrl+C at Step 2 -> user answers 'y' (graceful exit + state saved)
    events = iter([
        "ctrlc-agent",         # agent name
        str(proj_dir),         # dir
        "local",               # env mode
        KeyboardInterrupt(),   # Ctrl+C at datasource prompt
        "n",                   # do NOT exit
        "own",                 # datasource choice
        "sqlite",              # db type
        "local_db",            # logical id
        str(tmp_path / "c.db"),
        "mock",                # llm provider
        KeyboardInterrupt(),   # Ctrl+C at model name prompt
        "y",                   # YES, exit gracefully
    ])

    def fake_input(_p):
        ev = next(events)
        if isinstance(ev, BaseException):
            raise ev
        return ev

    buf = io.StringIO()
    res = run_agent_wizard(input_fn=fake_input, output_stream=buf, projects_root=tmp_path, dry_run=True)
    assert res["interrupted"] is True
    assert res["completed_step"] == 1
    assert (proj_dir / STATE_FILENAME).exists()
    saved = json.loads((proj_dir / STATE_FILENAME).read_text(encoding="utf-8"))
    assert saved["completed_step"] == 1
    assert "Exiting gracefully" in buf.getvalue()


def test_core_kg_mcp_tools_and_cli_commands(tmp_path, monkeypatch, capsys):
    import sqlite3
    from agentfrontier import AgentFrontier, ConnectionConfig
    from agentfrontier.agents.mcp_http import AgentFrontierMCPHandler
    from agentfrontier.governance import Governance, RulePDP

    db_path = tmp_path / "core_kg.db"
    with sqlite3.connect(db_path) as cx:
        cx.execute("CREATE TABLE customers (customer_id INTEGER PRIMARY KEY, full_name TEXT, email TEXT)")
        cx.execute("CREATE TABLE loans (loan_id INTEGER PRIMARY KEY, customer_id INTEGER REFERENCES customers(customer_id), amount REAL)")
        cx.commit()

    conn = ConnectionConfig.from_json({"id": "local_sql", "type": "sqlite", "properties": {"path": str(db_path)}})
    af = AgentFrontier.create()
    gov = Governance(RulePDP({"rules": [{"id": "r1", "effect": "allow", "match": {"action": ["read", "query"]}}]}))
    handler = AgentFrontierMCPHandler(af, [conn], governance=gov)

    tool_names = {t["name"] for t in handler.tool_definitions()}
    for expected in ("build_knowledge_graph", "extract_metadata", "get_lineage", "get_lineage_graph", "get_classifications", "get_labels", "get_policies", "transform_metadata"):
        assert expected in tool_names

    def _call(name, args=None):
        code, res = handler.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": name, "arguments": args or {}}})
        assert code == 200
        return json.loads(res["result"]["content"][0]["text"])

    kg_res = _call("build_knowledge_graph", {"force": True})
    assert kg_res["built"] is True and kg_res["datasets"] == 2

    # Ensure metadata-dependent MCP tools use Knowledge Graph (zero af.open calls!)
    orig_open = af.open
    open_calls = []

    def tracked_open(*a, **kw):
        open_calls.append(1)
        return orig_open(*a, **kw)

    monkeypatch.setattr(af, "open", tracked_open)
    lin = _call("get_lineage")
    assert lin["from_knowledge_graph"] is True and any(e["source"] == "customers" and e["target"] == "loans" for e in lin["edges"])
    lg = _call("get_lineage_graph")
    assert lg["from_knowledge_graph"] is True and "flowchart LR" in lg["mermaid"]
    cls = _call("get_classifications")
    assert cls["from_knowledge_graph"] is True and any(c["field"] == "email" for c in cls["classifications"])
    lbls = _call("get_labels")
    assert lbls["from_knowledge_graph"] is True and len(lbls["labels"]) >= 1
    pols = _call("get_policies")
    assert len(pols["governance_rules"]) == 1
    tr = _call("transform_metadata", {"target_format": "datahub"})
    assert tr["from_knowledge_graph"] is True and tr["count"] >= 1
    assert len(open_calls) == 0  # KG served all of them without raw DB calls!

    # Explicit raw metadata call DOES invoke af.open
    raw = _call("extract_metadata", {"entity": "dataset"})
    assert raw["raw_api"] is True and raw["count"] == 2 and len(open_calls) == 1

    # Verify CLI commands work against connection.json
    conn_file = tmp_path / "conn.json"
    conn_file.write_text(json.dumps({"id": "local_sql", "type": "sqlite", "properties": {"path": str(db_path)}}), encoding="utf-8")
    for cli_args in (
        ["kg-build", str(conn_file)],
        ["lineage", str(conn_file), "--graph"],
        ["classify", str(conn_file)],
        ["labels", str(conn_file)],
        ["policies", str(conn_file)],
        ["transform", str(conn_file), "--format", "datahub"],
    ):
        assert main(cli_args) == 0
        out_txt = capsys.readouterr().out
        assert json.loads(out_txt) is not None


def test_deploy_local_webapp_start_mcp_uses_local_mcp(tmp_path, monkeypatch):
    from agentfrontier.agents import cloud_provisioner as cp
    from agentfrontier.agents import local_mcp as lm

    proj = tmp_path / "local-app"
    proj.mkdir()
    (proj / "agent.spec.json").write_text(json.dumps({"name": "local-app"}), encoding="utf-8")
    (proj / "config.json").write_text(json.dumps({"data_sources": []}), encoding="utf-8")

    called = {}
    monkeypatch.setattr(lm, "start_local_mcp", lambda **kw: (called.update(kw), {"mcp_url": "http://127.0.0.1:8765/mcp", "running": True})[1])
    res = cp.deploy_local_webapp(proj, start_mcp=True, start_webapp=False, mcp_port=8765)
    assert called["project_dir"] == proj.resolve()
    assert res["mcp_url"] == "http://127.0.0.1:8765/mcp"
    assert res["mcp_health"] in ("ok", "failed")
    assert "agentfrontier start" in res["mcp_start_cmd"]
    assert res["mcp_stop_cmd"] == "agentfrontier stop"
    web_src = (proj / "webapp.py").read_text(encoding="utf-8")
    assert ".env" in web_src
    assert "call_mcp" in web_src and "list_sources" in web_src and "generate_sql" in web_src and "run_query" in web_src
    assert "Agent Trace" in web_src and "LLM_MODEL" in web_src and "Database:" in web_src
    assert "Generated by AgentFrontier" in web_src and "https://devfrontierai.com" in web_src
    assert "https://github.com/devfrontierai/AgentFrontier" in web_src and "Disclaimer:" in web_src

    local_mock = cp.estimate_monthly_cost("local", llm_provider="mock", model="mock-analyst")
    assert local_mock["total_max_usd"] == 0.0
    local_gem = cp.estimate_monthly_cost("local", llm_provider="gemini", model="gemini-2.5-flash")
    assert local_gem["total_min_usd"] == 1.0 and local_gem["total_max_usd"] == 10.0
    assert all("Azure" not in i["component"] and "Foundry" not in i["component"] for i in local_gem["items"])


def test_cross_rg_containerapp_env_resolution_and_cleanup_preservation(tmp_path: Path, monkeypatch) -> None:
    import json
    import subprocess
    from agentfrontier.agents import mcp_deploy as md

    env_id = "/subscriptions/5ef7f614-25b2-4096-93df-f3e2803b07e4/resourceGroups/rg-ai-learning-prerak/providers/Microsoft.App/managedEnvironments/cae-healthsure-eastus2"
    calls: list[list[str]] = []

    def fake_run(cmd, *args, **kwargs):
        calls.append(list(cmd))
        joined = " ".join(cmd)
        if "containerapp env show" in joined:
            if "rg-ai-learning-prerak" in cmd:
                return subprocess.CompletedProcess(cmd, 0, json.dumps({"id": env_id, "location": "East US 2"}), "")
            return subprocess.CompletedProcess(cmd, 1, "", "ResourceNotFound")
        if "containerapp env list" in joined and "-g" not in cmd:
            return subprocess.CompletedProcess(
                cmd, 0,
                json.dumps([{"name": "cae-healthsure-eastus2", "rg": "rg-ai-learning-prerak", "id": env_id, "location": "East US 2"}]),
                "",
            )
        if "containerapp env list" in joined and "-g" in cmd:
            return subprocess.CompletedProcess(cmd, 0, "[]", "")
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(md.subprocess, "run", fake_run)

    # 1. Cross-RG by name without explicit containerapp_env_rg (auto-discovers rg-ai-learning-prerak)
    r1 = md._resolve_containerapp_env("az", "rg-agentfrontier-cus", containerapp_env="cae-healthsure-eastus2")
    assert r1["resource_group"] == "rg-ai-learning-prerak"
    assert r1["id"] == env_id
    assert r1["pre_existing"] is True

    # 2. Cross-RG with explicit containerapp_env_rg
    r2 = md._resolve_containerapp_env("az", "rg-agentfrontier-cus", containerapp_env="cae-healthsure-eastus2", containerapp_env_rg="rg-ai-learning-prerak")
    assert r2["id"] == env_id and r2["pre_existing"] is True

    # 3. Full ARM resource ID
    r3 = md._resolve_containerapp_env("az", "rg-agentfrontier-cus", containerapp_env=env_id)
    assert r3["name"] == "cae-healthsure-eastus2" and r3["resource_group"] == "rg-ai-learning-prerak"

    # 4. Omitted env when target RG has none -> falls back to subscription-wide env
    r4 = md._resolve_containerapp_env("az", "rg-agentfrontier-cus", default_name="ecommerce-orders-agent-mcp-env")
    assert r4["name"] == "cae-healthsure-eastus2" and r4["resource_group"] == "rg-ai-learning-prerak" and r4["pre_existing"] is True

    # 5. Cleanup skips pre_existing_envs
    dep_dir = tmp_path / "deployments"
    dep_dir.mkdir(parents=True, exist_ok=True)
    (dep_dir / ".af_provisioned.json").write_text(json.dumps({"pre_existing_envs": ["ecommerce-orders-agent-mcp-env"]}), encoding="utf-8")
    calls.clear()
    monkeypatch.setattr(md, "_find_az", lambda: "az")
    md.delete_dedicated_mcp_container_app(agent_name="ecommerce-orders-agent", resource_group="rg-agentfrontier-cus", deployments_dir=dep_dir)
    assert not any("containerapp env delete" in " ".join(c) for c in calls)


def test_enterprise_vs_public_firewall_and_mcp_ip_allowlist(monkeypatch) -> None:
    from agentfrontier.agents import cloud_provisioner as cp

    cli_calls: list[list[str]] = []
    monkeypatch.setattr(cp, "_find_cli", lambda name: "az")
    monkeypatch.setattr(cp, "_detect_public_ip", lambda: "203.0.113.10")

    def fake_try(cmd):
        cli_calls.append(list(cmd))
        if cmd[1:4] == ["group", "show", "--name"]:
            return 0, "eastus", ""
        if cmd[1:4] == ["postgres", "flexible-server", "show"]:
            return 1, "", "NotFound"
        if cmd[1:4] == ["keyvault", "show", "--name"]:
            return 0, "{}", ""
        return 0, "", ""

    monkeypatch.setattr(cp, "_try_cli", fake_try)
    monkeypatch.setattr(cp, "_run_cli", lambda cmd, input_text=None: (cli_calls.append(list(cmd)), "")[1])

    # Enterprise mode: only client IP, never 0.0.0.0 - 255.255.255.255
    res_ent = cp.provision_cloud_database(
        "azure", server_name="af-pg-ent", resource_group="rg-ent",
        firewall_mode="enterprise", client_ip="203.0.113.10",
    )
    assert res_ent["firewall_mode"] == "enterprise"
    assert any("--public-access" in c and "203.0.113.10" in c for c in cli_calls)
    assert any("AllowAgentFrontierLocal" in c and "203.0.113.10" in c for c in cli_calls)
    assert not any("255.255.255.255" in c for c in cli_calls)

    # Public mode: 0.0.0.0 - 255.255.255.255
    cli_calls.clear()
    res_pub = cp.provision_cloud_database(
        "azure", server_name="af-pg-pub", resource_group="rg-pub", firewall_mode="public",
    )
    assert res_pub["firewall_mode"] == "public"
    assert any("AllowAgentFrontier" in c and "255.255.255.255" in c for c in cli_calls)

    # Allow MCP Container App outbound IPs after Step 3 deploy
    cli_calls.clear()
    added = cp.allow_mcp_ips_on_cloud_db(
        "azure", server_name="af-pg-ent", outbound_ips=["20.1.2.3", "20.1.2.4"], resource_group="rg-ent",
    )
    assert added == ["20.1.2.3", "20.1.2.4"]
    assert any("AllowAgentFrontierMCP_1" in c and "20.1.2.3" in c for c in cli_calls)
    assert any("AllowAgentFrontierMCP_2" in c and "20.1.2.4" in c for c in cli_calls)
