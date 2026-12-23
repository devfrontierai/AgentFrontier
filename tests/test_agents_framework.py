"""Unit tests for the AgentFrontier agent framework (AgentFactory, LLMGateway, FoundryMemory, Orchestrator)."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from agentfrontier import (
    AgentFactory,
    AgentFrontier,
    AgentFrontierError,
    AgentPlatform,
    AgentSpec,
    AzureKeyVaultSecretResolver,
    ConnectionConfig,
    DeploymentConfig,
    FoundryMemoryManager,
    LLMConfig,
    MCPAuthConfig,
    MCPAuthMode,
    MCPAuthenticator,
    SQLiteMemoryStore,
)
from agentfrontier.cache import MemoryCacheStore, SemanticCache
from agentfrontier.governance import Governance, RuleClassifier, RulePDP


def _make_sqlite_db(path: Path) -> ConnectionConfig:
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE patients (patient_id TEXT PRIMARY KEY, name TEXT)")
        conn.execute("INSERT INTO patients VALUES ('P1', 'Alice')")
    return ConnectionConfig.from_json({
        "id": "hospital_test",
        "type": "sqlite",
        "properties": {"path": str(path)},
    })


def test_agent_factory_all_platforms(tmp_path: Path) -> None:
    conn = _make_sqlite_db(tmp_path / "h.db")
    af = AgentFrontier()
    factory = af.agent_factory(memory_store=SQLiteMemoryStore(tmp_path / "mem.db"))

    for platform in [
        AgentPlatform.MICROSOFT_FOUNDRY,
        AgentPlatform.LANGGRAPH,
        AgentPlatform.GOOGLE_ADK,
        AgentPlatform.AWS_AGENT_SDK,
    ]:
        agent = factory.create(
            AgentSpec(
                name=f"agent_{platform}",
                role="hospital analyst",
                instructions="Analyze patient records.",
                platform=platform,
                data_sources=[conn],
            )
        )
        res = agent.run("List patients", actor_id="P1", actor_role="patient")
        assert res.platform == platform
        assert res.provider == "mock"
        assert "Alice" in res.context_used or "patients" in res.context_used
        assert res.thread_id.startswith("thread_")


def test_foundry_memory_persistence(tmp_path: Path) -> None:
    mem_db = tmp_path / "foundry_mem.db"
    af = AgentFrontier()
    factory = af.agent_factory(memory_store=SQLiteMemoryStore(mem_db))
    agent = factory.create(
        AgentSpec(
            name="foundry_reconciler",
            role="reconciliation agent",
            instructions="Track patient claims.",
            platform=AgentPlatform.MICROSOFT_FOUNDRY,
        )
    )
    r1 = agent.run("Check claim CLM-100", actor_id="PAT-1", actor_role="patient")
    r2 = agent.run("What did I just ask?", thread_id=r1.thread_id, actor_id="PAT-1", actor_role="patient")
    assert r2.thread_id == r1.thread_id

    # New manager reading same SQLite file sees persisted thread & runs
    mgr = FoundryMemoryManager(SQLiteMemoryStore(mem_db))
    msgs = mgr.store.get_messages(r1.thread_id)
    assert len(msgs) == 4
    runs = mgr.store.list_runs(r1.thread_id)
    assert len(runs) == 2


def test_multi_agent_orchestrator_and_llm_reconfigure(tmp_path: Path) -> None:
    conn = _make_sqlite_db(tmp_path / "h2.db")
    af = AgentFrontier()
    factory = af.agent_factory()
    orch = factory.create_orchestrator(
        [
            AgentSpec(
                name="reconciler",
                role="reconciliation specialist",
                instructions="Reconcile data.",
                platform=AgentPlatform.MICROSOFT_FOUNDRY,
                data_sources=[conn],
            ),
            AgentSpec(
                name="qa",
                role="patient support",
                instructions="Answer questions.",
                platform=AgentPlatform.LANGGRAPH,
                data_sources=[conn],
            ),
        ],
        strategy="supervisor",
    )
    res = orch.run("Please help with patient support", actor_id="PAT-1", actor_role="patient")
    assert res.agent_results[0].agent_name == "qa"

    orch.reconfigure_llm(LLMConfig(provider="openai", api_key=None))
    with pytest.raises(AgentFrontierError) as exc:
        orch.run("Need reconciliation", target_agent="reconciler")
    assert exc.value.code == "AUTH_FAILED"


def test_sdk_deploy_microsoft_foundry_local_manifest(tmp_path: Path) -> None:
    conn = _make_sqlite_db(tmp_path / "h3.db")
    af = AgentFrontier()
    factory = af.agent_factory()
    orch = factory.create_orchestrator(
        [
            AgentSpec(
                name="patient_concierge",
                role="patient support",
                instructions="Answer patient questions.",
                platform=AgentPlatform.MICROSOFT_FOUNDRY,
                data_sources=[conn],
            ),
            AgentSpec(
                name="provider_auditor",
                role="provider audit",
                instructions="Audit claims.",
                platform=AgentPlatform.MICROSOFT_FOUNDRY,
                data_sources=[conn],
            ),
        ],
        strategy="supervisor",
    )

    dep = af.deploy(
        orch,
        DeploymentConfig(
            platform=AgentPlatform.MICROSOFT_FOUNDRY,
            project_name="hospital-foundry-proj",
            environment="staging",
            output_dir=tmp_path / "deploy_out",
        ),
    )
    assert dep.status == "deployed"
    assert dep.mode == "local_manifest"
    assert dep.platform == AgentPlatform.MICROSOFT_FOUNDRY
    assert len(dep.agents) == 2
    assert dep.manifest_path is not None and Path(dep.manifest_path).exists()

    assert af.deployment_status(dep.deployment_id).status == "deployed"
    assert len(af.list_deployments(AgentPlatform.MICROSOFT_FOUNDRY)) == 1

    stopped = af.undeploy(dep.deployment_id)
    assert stopped.status == "stopped"


def test_sdk_deploy_microsoft_foundry_remote_mocked(tmp_path: Path, monkeypatch) -> None:
    import io
    import json
    import urllib.request

    conn = _make_sqlite_db(tmp_path / "h4.db")
    af = AgentFrontier()
    agent = af.agent_factory().create(
        AgentSpec(
            name="foundry_agent",
            role="analyst",
            instructions="Analyze records.",
            platform=AgentPlatform.MICROSOFT_FOUNDRY,
            data_sources=[conn],
        )
    )

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    monkeypatch.setattr(
        urllib.request,
        "urlopen",
        lambda req, timeout=30: FakeResp(json.dumps({"id": "asst_remote_123"}).encode("utf-8")),
    )

    dep = af.deploy(
        agent,
        DeploymentConfig(
            platform=AgentPlatform.MICROSOFT_FOUNDRY,
            project_name="prod-foundry",
            environment="prod",
            endpoint="https://my-foundry.services.ai.azure.com/api/projects/prod-foundry",
            api_key="test-token",
            model_deployment="gpt-4o",
        ),
    )
    assert dep.mode == "remote"
    assert dep.status == "deployed"
    assert dep.agents[0].remote_agent_id == "asst_remote_123"
    assert dep.agents[0].model == "gpt-4o"


def test_mcp_auth_entra_agent_and_user_fallback_and_prod_policy() -> None:
    # Prod blocks unauthenticated
    with pytest.raises(AgentFrontierError) as exc:
        MCPAuthConfig(mode=MCPAuthMode.UNAUTHENTICATED, environment="prod").validate_for_environment()
    assert exc.value.code == "POLICY_DENIED"

    # Entra ID agent identity
    auth = MCPAuthenticator(
        MCPAuthConfig(mode=MCPAuthMode.ENTRA_ID, environment="prod", verify_signature=False),
        token_decoder=lambda tok, _cfg: (
            {"oid": "agent-oid-1", "azp": "app-123", "idtyp": "app", "exp": 9999999999}
            if tok == "agent.jwt.tok"
            else {"oid": "user-oid-9", "preferred_username": "alice@example.com", "exp": 9999999999}
        ),
    )
    id_agent = auth.authenticate({"Authorization": "Bearer agent.jwt.tok"})
    assert id_agent.identity_type == "agent"
    assert id_agent.subject == "agent-oid-1"

    # Failover to user identity when agent identity absent
    id_user = auth.authenticate({"Authorization": "Bearer user.jwt.tok"})
    assert id_user.identity_type == "user"
    assert id_user.subject == "user-oid-9"


def test_semantic_cache_diagnostics_and_governed_session(tmp_path: Path) -> None:
    db = tmp_path / "gov.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE patients (patient_id TEXT, email TEXT, dob TEXT)")
        c.execute("INSERT INTO patients VALUES ('P1', 'alice@example.com', '1990-01-01')")

    pdp = RulePDP({
        "rules": [{
            "id": "mask-pii",
            "effect": "allow",
            "match": {"action": ["query", "sample", "read"]},
            "obligations": [{"type": "mask", "fields": ["email", "dob"], "method": "partial", "keep": 4}],
        }]
    })
    gov = Governance(pdp, subject="analyst", purpose="reconcile", classifier=RuleClassifier.builtin())
    cache = SemanticCache(MemoryCacheStore())
    af = AgentFrontier(governance=gov, llm_config=LLMConfig(provider="mock"), semantic_cache=cache)
    conn = ConnectionConfig.from_json({"id": "h", "type": "sqlite", "properties": {"path": str(db)}})

    agent = af.agent_factory().create(
        AgentSpec(name="gov_agent", role="analyst", instructions="Check", data_sources=[conn])
    )
    tool_res = agent.invoke_tool("h_run_query", sql="SELECT patient_id, email, dob FROM patients")
    assert tool_res["rows"][0]["email"].startswith("*")
    assert tool_res["diagnostics"]["execution_path"] == "deterministic_api"
    assert tool_res["diagnostics"]["governance_applied"] is True

    # Deterministic run_query executes live (no SemanticCache on deterministic DB reads)
    tool_res2 = agent.invoke_tool("h_run_query", sql="select patient_id, email, dob from patients;")
    assert tool_res2["diagnostics"]["execution_path"] == "deterministic_api"

    # LLM SemanticCache hit saves tokens (and Foundry platform auto-selects FoundryCacheStore)
    from agentfrontier.agents import FoundryCacheStore

    assert isinstance(agent.llm_gateway.semantic_cache.store, MemoryCacheStore)
    foundry_af = AgentFrontier(llm_config=LLMConfig(provider="mock"))
    foundry_factory = foundry_af.agent_factory()
    foundry_agent = foundry_factory.create(
        AgentSpec(name="f_agent", role="analyst", instructions="Check", platform=AgentPlatform.MICROSOFT_FOUNDRY, data_sources=[conn])
    )
    assert isinstance(foundry_agent.llm_gateway.semantic_cache.store, FoundryCacheStore)

    r1 = agent.run("Summarize patients", actor_id="U1", actor_role="user")
    assert r1.diagnostics["execution_path"] == "llm_api"
    r2 = agent.run("summarize patients?", thread_id=r1.thread_id, actor_id="U1", actor_role="user")
    assert r2.diagnostics["execution_path"] == "semantic_cache_hit"
    assert r2.diagnostics["tokens_saved"] > 0


def test_azure_keyvault_secret_resolver_managed_identity(monkeypatch) -> None:
    import io
    import json
    import urllib.request

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

    def fake_urlopen(req, timeout=10):
        url = req.full_url if hasattr(req, "full_url") else str(req)
        if "169.254.169.254" in url:
            return FakeResp(json.dumps({"access_token": "mi-token"}).encode("utf-8"))
        return FakeResp(json.dumps({"value": "super-secret-pg-pw"}).encode("utf-8"))

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    resolver = AzureKeyVaultSecretResolver("https://myvault.vault.azure.net", allow_cli_fallback=False)
    af = AgentFrontier(secret_resolvers=[resolver])
    assert af.secrets.resolve("${akv:pg-password}") == "super-secret-pg-pw"


def test_knowledge_graph_nl2sql_and_governed_session_sql(tmp_path: Path) -> None:
    from agentfrontier import GovernedSessionSQL

    db = tmp_path / "kg_test.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE patients (patient_id TEXT PRIMARY KEY, full_name TEXT, email TEXT, dob TEXT)")
        c.execute("INSERT INTO patients VALUES ('P1', 'Alice', 'alice@example.com', '1990-05-12')")

    pdp = RulePDP({
        "rules": [{
            "id": "mask-pii",
            "effect": "allow",
            "match": {"action": ["query", "sample"]},
            "obligations": [{"type": "mask", "fields": ["email", "dob"], "method": "partial", "keep": 4}],
        }]
    })
    gov = Governance(pdp, subject="analyst", purpose="reconcile", classifier=RuleClassifier.builtin())
    cache = SemanticCache(MemoryCacheStore())
    af = AgentFrontier(governance=gov, llm_config=LLMConfig(provider="mock"), semantic_cache=cache)
    conn = ConnectionConfig.from_json({"id": "hosp", "type": "sqlite", "properties": {"path": str(db)}})

    # Direct GovernedSessionSQL rewrite check
    rewriter = GovernedSessionSQL(gov, source="hosp", dialect="sqlite")
    rw = rewriter.rewrite("SELECT patient_id, full_name, email, dob FROM patients")
    assert rw.rewritten is True
    assert rw.masked_fields == ["dob", "email"]
    assert "substr" in rw.governed_sql

    # Two-step MCP/Tool flow: generate_sql (from English without table/column names) -> run_query
    agent = af.agent_factory().create(
        AgentSpec(name="kg_agent", role="analyst", instructions="Use KG SQL.", data_sources=[conn])
    )
    gen = agent.invoke_tool("hosp_generate_sql", question="Show all patient records")
    assert "patients" in gen["kg_tables"]
    assert gen["governance"]["rewritten"] is True
    assert "email" in gen["governance"]["masked_fields"]

    exec_res = agent.invoke_tool("hosp_run_query", sql=gen["governed_sql"])
    assert exec_res["rows"][0]["full_name"] == "Alice"
    assert exec_res["rows"][0]["email"].startswith("*")
    assert exec_res["rows"][0]["dob"].startswith("*")

    # Second paraphrased English question hits SemanticCache via HybridSemanticMatcher
    gen2 = agent.invoke_tool("hosp_generate_sql", question="List all patient records please")
    assert gen2["diagnostics"]["execution_path"] == "semantic_cache_hit"
    assert gen2["diagnostics"]["semantic_cache"]["match_type"] in ("exact", "hybrid_tfidf_subword", "dense_embedding")
    assert gen2["diagnostics"]["knowledge_graph"]["kg_used"] is True
    assert gen2["diagnostics"]["policy"]["sql_rewritten"] is True

    # Test HybridSemanticMatcher with domain-supplied synonym_groups & entity guardrail
    from agentfrontier.agents.semantic_match import HybridSemanticMatcher

    domain_synonyms = (
        ("contact", "email", "phone"),
        ("policy", "coverage", "plan", "insurance"),
    )
    matcher = HybridSemanticMatcher(threshold=0.52, synonym_groups=domain_synonyms)
    s_hit, _ = matcher.similarity(
        "Find contact details and policy number for Sarah Jenkins",
        "Look up email phone and insurance coverage for Sarah Jenkins",
    )
    assert s_hit >= 0.52
    _, _, no_cross = matcher.find_best(
        "Find contact details for Marcus Vance",
        [("Find contact details for Sarah Jenkins", {"ok": 1})],
    )
    assert no_cross is None

    # Generalized MCP handler exposes domain-independent tools
    from agentfrontier.agents import AgentFrontierMCPHandler

    mcp = AgentFrontierMCPHandler(af, [conn])
    assert set(mcp.tools.keys()) == {
        "list_sources", "list_datasets", "describe_dataset", "sample_rows", "generate_sql", "run_query",
        "build_knowledge_graph", "extract_metadata", "get_lineage", "get_lineage_graph",
        "get_classifications", "get_labels", "get_policies", "transform_metadata",
    }
    _, src_res = mcp.handle_jsonrpc({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "list_sources", "arguments": {}}})
    assert "hosp" in src_res["result"]["content"][0]["text"]


def test_cli_agent_lifecycle_templates_single_and_multi(tmp_path: Path, capsys) -> None:
    import json
    from agentfrontier.cli import main as cli_main

    db = tmp_path / "orders.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE orders (order_id TEXT PRIMARY KEY, customer_email TEXT, total REAL)")
        c.execute("INSERT INTO orders VALUES ('ORD-1', 'bob@example.com', 99.5)")

    agent_dir = tmp_path / "retail_agent"
    assert cli_main(["agent", "templates"]) == 0
    assert "single-analyst" in capsys.readouterr().out

    # 1. Init from single-analyst template
    assert cli_main(["agent", "init", str(agent_dir), "--name", "retail-bot", "--template", "single-analyst"]) == 0
    init_out = json.loads(capsys.readouterr().out)
    assert init_out["mode"] == "single"

    # 2. Add a data source via CLI
    assert cli_main(["agent", "add-source", str(agent_dir), "--id", "retail_db", "--type", "sqlite", "--path", str(db)]) == 0
    assert json.loads(capsys.readouterr().out)["total_sources"] == 1

    # 3. Run single agent via CLI
    assert cli_main(["agent", "run", str(agent_dir), "List orders"]) == 0
    run_out = json.loads(capsys.readouterr().out)
    assert run_out["agent_name"] == "retail-bot"

    # 4. Add a second role -> automatically upgrades to multi-agent orchestration
    assert cli_main([
        "agent", "add-role", str(agent_dir),
        "--name", "refund-auditor",
        "--role", "refund audit",
        "--instructions", "Audit refunds.",
    ]) == 0
    role_out = json.loads(capsys.readouterr().out)
    assert role_out["mode"] == "multi"
    assert role_out["total_agents"] == 2

    # 5. Deploy multi-agent orchestrator to Microsoft Foundry via CLI (dry-run)
    assert cli_main(["agent", "deploy", str(agent_dir), "--env", "staging", "--dry-run"]) == 0
    dep_out = json.loads(capsys.readouterr().out)
    assert dep_out["status"] == "deployed"
    assert len(dep_out["agents"]) == 2
    assert "retail_db" in dep_out["metadata"]["knowledge_graph"]


def test_cli_full_developer_lifecycle_and_sample_dbs(tmp_path: Path, capsys, monkeypatch) -> None:
    import io
    import json
    from unittest.mock import MagicMock
    from agentfrontier.cli import main as cli_main
    from agentfrontier.agents import sample_dbs

    agent_dir = tmp_path / "loan_agent"

    # 1. create agent <name> <description> -t <template> -auth entra --agent-type conversational -d <dir>
    assert cli_main([
        "create", "agent", "loan-auditor", "Audit banking loans and notify borrowers",
        "-t", "single-analyst", "-auth", "entra", "--agent-type", "conversational", "-d", str(agent_dir), "--yes",
    ]) == 0
    create_out = json.loads(capsys.readouterr().out)
    assert create_out["created"] is True
    assert create_out["auth_mode"] == "entra"
    assert create_out["agent_type"] == "conversational"
    assert (agent_dir / "config.json").exists()
    assert (agent_dir / "deploy.json").exists()
    assert (agent_dir / "agent.spec.json").exists()
    assert (agent_dir / "policy.json").exists()
    assert json.loads((agent_dir / "config.json").read_text(encoding="utf-8"))["agent_type"] == "conversational"

    # 2. add datasource --type postgresql --connection-config <file> with Key Vault
    pg_cfg = tmp_path / "pg_conn.json"
    pg_cfg.write_text(json.dumps({
        "id": "loans_pg",
        "host": "bank-pg.postgres.database.azure.com",
        "port": 5432,
        "database": "banking_loan",
        "user": "pgadmin",
    }), encoding="utf-8")
    assert cli_main([
        "add", "datasource", str(agent_dir),
        "--type", "postgresql",
        "--connection-config", str(pg_cfg),
        "--keyvault-url", "https://bank-kv.vault.azure.net/",
        "--password-secret", "pg-admin-pwd",
    ]) == 0
    ds_out = json.loads(capsys.readouterr().out)
    assert ds_out["added"] is True
    assert "loans_pg" in ds_out["data_sources"]
    cfg_data = json.loads((agent_dir / "config.json").read_text(encoding="utf-8"))
    assert cfg_data["keyvault_url"] == "https://bank-kv.vault.azure.net/"
    assert cfg_data["data_sources"][0]["properties"]["password"] == "${akv:pg-admin-pwd}"

    # Add second & third sqlite datasources then delete multiple
    db1 = tmp_path / "extra1.db"
    db2 = tmp_path / "extra2.db"
    assert cli_main(["add", "datasource", str(agent_dir), "--type", "sqlite", "--id", "extra_1", "--path", str(db1)]) == 0
    capsys.readouterr()
    assert cli_main(["add", "datasource", str(agent_dir), "--type", "sqlite", "--id", "extra_2", "--path", str(db2)]) == 0
    capsys.readouterr()

    assert cli_main(["delete", "datasource", str(agent_dir), "--id", "extra_1", "--id", "extra_2"]) == 0
    del_out = json.loads(capsys.readouterr().out)
    assert set(del_out["removed"]) == {"extra_1", "extra_2"}
    assert del_out["remaining"] == ["loans_pg"]

    # 3. add task -> auto-orchestrates multi-agent plan from English spec
    assert cli_main([
        "add", "task", str(agent_dir),
        "Continuously monitor loan records, reconcile payments against schedules, and notify customers on mismatch",
    ]) == 0
    task_out = json.loads(capsys.readouterr().out)
    assert task_out["orchestrated"] is True
    assert task_out["mode"] == "multi"
    assert task_out["strategy"] == "supervisor"
    assert len(task_out["agents"]) == 3

    # 4. add governance via --policy file and mocked --policy-endpoint
    pol_file = tmp_path / "custom_policy.json"
    pol_file.write_text(json.dumps({
        "rules": [{"id": "mask-ssn", "effect": "allow", "match": {"action": ["query"]}, "obligations": []}]
    }), encoding="utf-8")
    assert cli_main(["add", "governance", str(agent_dir), "--policy", str(pol_file)]) == 0
    gov_out = json.loads(capsys.readouterr().out)
    assert gov_out["governance_configured"] is True
    assert gov_out["rules_count"] == 1

    mock_resp = MagicMock()
    mock_resp.read.return_value = json.dumps({
        "rules": [
            {"id": "r1", "effect": "allow", "match": {"action": ["query"]}, "obligations": []},
            {"id": "r2", "effect": "allow", "match": {"action": ["sample"]}, "obligations": []},
        ]
    }).encode("utf-8")
    mock_resp.__enter__.return_value = mock_resp
    mock_resp.__exit__.return_value = False
    monkeypatch.setattr("urllib.request.urlopen", lambda req, timeout=20: mock_resp)
    assert cli_main(["add", "governance", str(agent_dir), "--policy-endpoint", "https://policy.example.com/rules.json"]) == 0
    gov_ep_out = json.loads(capsys.readouterr().out)
    assert gov_ep_out["source"] == "endpoint"
    assert gov_ep_out["rules_count"] == 2

    # 5a. deploy-mcp <dir> -> deploys dedicated 1-to-1 MCP Container App and saves URL
    monkeypatch.setattr(
        "agentfrontier.agents.mcp_deploy.deploy_dedicated_mcp_container_app",
        lambda *a, **kw: {
            "container_app_name": "loan-auditor-mcp",
            "mcp_server_url": "https://loan-auditor-mcp.example.azurecontainerapps.io/mcp",
            "bundle_dir": str(agent_dir / "deployments" / "mcp_server"),
            "resource_group": kw["resource_group"],
        },
    )
    assert cli_main([
        "deploy-mcp", str(agent_dir),
        "--resource-group", "devfrontierai",
        "--env", "prod",
    ]) == 0
    mcp_out = json.loads(capsys.readouterr().out)
    assert mcp_out["deployed"] is True
    assert mcp_out["mcp_server_url"] == "https://loan-auditor-mcp.example.azurecontainerapps.io/mcp"

    # 5. deploy <dir> -> returns portal_url
    monkeypatch.setattr(
        "agentfrontier.secrets.AzureKeyVaultSecretResolver.resolve",
        lambda self, name: f"resolved-{name}",
    )
    monkeypatch.setattr(
        "agentfrontier.sdk.AgentFrontier.build_knowledge_graphs",
        lambda self, sources: {"sources": [s.id for s in sources], "tables": 0, "columns": 0},
    )
    assert cli_main([
        "deploy", str(agent_dir),
        "--platform", "microsoft_foundry",
        "--env", "prod",
        "--endpoint", "https://acct.services.ai.azure.com/api/projects/loan-proj",
        "--dry-run",
    ]) == 0
    dep_out = json.loads(capsys.readouterr().out)
    assert dep_out["status"] == "deployed"
    assert dep_out["portal_url"] == "https://ai.azure.com/?project=loan-proj"
    assert dep_out["metadata"]["dedicated_mcp"]["relation"] == "1-to-1"
    assert (agent_dir / "deployments" / "mcp_server" / "main.py").exists()
    assert (agent_dir / "deployments" / "mcp_server" / "Dockerfile").exists()
    assert (agent_dir / "deployments" / "mcp_server" / "agent.spec.json").exists()

    # 5b. uninstall <dir> -> deletes Foundry agent(s) + dedicated Container App
    monkeypatch.setattr("agentfrontier.agents.deploy._foundry_request", lambda method, url, token, body=None: {"deleted": True})
    monkeypatch.setattr(
        "agentfrontier.agents.mcp_deploy.delete_dedicated_mcp_container_app",
        lambda **kw: {"container_app_name": "loan-auditor-mcp", "resource_group": kw["resource_group"], "deleted": True},
    )
    assert cli_main([
        "uninstall", str(agent_dir),
        "--endpoint", "https://acct.services.ai.azure.com/api/projects/loan-proj",
        "--api-key", "Bearer test-token",
        "--resource-group", "devfrontierai",
    ]) == 0
    uninst_out = json.loads(capsys.readouterr().out)
    assert uninst_out["uninstalled"] is True
    assert uninst_out["container_app"]["deleted"] is True
    assert all(r["deleted"] is True for r in uninst_out["foundry"])

    # 6. sample-db-domains & create sample-db (mocked psycopg)
    assert cli_main(["sample-db-domains"]) == 0
    domains_out = json.loads(capsys.readouterr().out)
    domain_ids = {d["domain"] for d in domains_out}
    assert {"hospital-claims", "banking-loan", "banking-credit-card", "airline-booking", "ecommerce-orders", "hr-payroll"}.issubset(domain_ids)

    executed_sql: list[str] = []
    mock_cur = MagicMock()
    mock_cur.execute.side_effect = lambda sql, *a, **kw: executed_sql.append(sql)
    mock_cur.fetchone.return_value = None
    mock_cur.__enter__.return_value = mock_cur
    mock_cur.__exit__.return_value = False
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.__exit__.return_value = False
    import sys
    import types
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda *a, **kw: mock_conn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)

    res = sample_dbs.create_postgres_sample_db(
        "banking-loan",
        host="bank-pg.postgres.database.azure.com",
        user="pgadmin",
        password="secret",
    )
    assert res["created"] is True
    assert res["domain"] == "banking-loan"
    assert res["backend"] == "postgresql"
    assert any("CREATE TABLE IF NOT EXISTS loan_applications" in s for s in executed_sql)


def test_cli_interactive_prompt_on_empty_args(tmp_path: Path, capsys, monkeypatch) -> None:
    import io
    import json
    from agentfrontier.cli import main as cli_main

    proj = tmp_path / "prompt_agent"
    commands = "\n".join([
        f'create agent demo-bot "Interactive prompt agent" -t single-analyst -auth entra -d "{proj}" --yes',
        "sample-db-domains",
        "exit",
    ]) + "\n"
    fake_stdin = io.StringIO(commands)
    fake_stdin.isatty = lambda: True  # type: ignore[method-assign]
    monkeypatch.setattr("sys.stdin", fake_stdin)

    assert cli_main([]) == 0
    out = capsys.readouterr().out
    assert "AgentFrontier Interactive Prompt" in out
    assert "agentfrontier>" in out
    assert (proj / "config.json").exists()
    assert (proj / "deploy.json").exists()
    assert '"hospital-claims"' in out


def test_generalized_wizard_multi_db_and_visual_architecture(tmp_path: Path, monkeypatch) -> None:
    import io
    from unittest.mock import MagicMock
    from agentfrontier.agents import SAMPLE_DOMAINS, run_agent_wizard

    assert len(SAMPLE_DOMAINS) >= 12
    assert {
        "insurance-policy", "supply-chain-inventory", "telecom-billing",
        "real-estate-lease", "saas-subscriptions", "fraud-aml",
    }.issubset(SAMPLE_DOMAINS.keys())

    mock_cur = MagicMock()
    mock_cur.fetchone.return_value = None
    mock_cur.__enter__.return_value = mock_cur
    mock_cur.__exit__.return_value = False
    mock_conn = MagicMock()
    mock_conn.cursor.return_value = mock_cur
    mock_conn.__enter__.return_value = mock_conn
    mock_conn.__exit__.return_value = False
    import sys
    import types
    fake_psycopg = types.ModuleType("psycopg")
    fake_psycopg.connect = lambda *a, **kw: mock_conn  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "psycopg", fake_psycopg)
    monkeypatch.setattr(
        "agentfrontier.sdk.AgentFrontier.build_knowledge_graphs",
        lambda self, sources: {"sources": [s.id for s in sources]},
    )

    proj_dir = tmp_path / "risk_compliance_agent"
    answers = iter([
        "risk-compliance-agent",  # agent project name (first)
        str(proj_dir),            # project dir (first)
        "cloud",  # env_mode (asked once)
        "azure",  # cloud (asked once)
        "eastus2",  # region
        "devfrontierai",  # resource group
        "https://acct.services.ai.azure.com/api/projects/risk-proj",  # Foundry endpoint
        "sample",  # sample datasource
        "7,12",  # insurance-policy + fraud-aml
        "y",  # already has PostgreSQL
        "localhost",
        "5432",
        "postgres",
        "prefer",
        "",  # no Key Vault URI
        "secret",  # password
        "y",  # seed DBs
        "gpt-4.1-mini",  # cloud model name (no re-asking cloud vs local!)
        "n",  # skip auto model deploy
        "Reconcile insurance policies against AML alerts and notify compliance analysts",
        "conversational",
        "entra",
        "",  # built-in default governance
        "y",  # deploy now
        "prod",
    ])
    buf = io.StringIO()
    res = run_agent_wizard(input_fn=lambda _: next(answers), output_stream=buf, projects_root=tmp_path, dry_run=True)
    rendered = buf.getvalue()

    assert res["selected_domains"] == ["insurance-policy", "fraud-aml"]
    assert len(res["seeded_dbs"]) == 2
    assert res["orchestration"]["mode"] == "multi"
    assert "AgentFrontier Visual Architecture Plan" in rendered
    assert "insurance_policy_pg" in rendered
    assert "fraud_aml_pg" in rendered
    assert res["deployment"]["status"] == "deployed"
    assert res["deployment"]["metadata"]["dedicated_mcp"]["relation"] == "1-to-1"


def test_sdk_cloud_provisioner_and_local_webapp(tmp_path: Path) -> None:
    from agentfrontier.sdk import AgentFrontier

    af = AgentFrontier.create()
    for cloud in ("azure", "aws", "gcp"):
        db_res = af.provision_cloud_database(cloud, server_name="af-demo-pg", dry_run=True)
        assert db_res["status"] == "dry_run_planned"
        assert db_res["cloud"] == cloud
        assert "keyvault_instructions" in db_res
        mod_res = af.deploy_cloud_model(cloud, dry_run=True)
        assert mod_res["status"] == "dry_run_planned"
        assert mod_res["cloud"] == cloud


def test_local_mcp_start_status_stop(tmp_path: Path, capsys) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("uvicorn")
    import json
    import socket
    from agentfrontier.cli import main as cli_main

    # Pick an ephemeral free port
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]

    db = tmp_path / "local.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE items (id TEXT PRIMARY KEY, name TEXT)")
        c.execute("INSERT INTO items VALUES ('I1', 'Widget')")

    agent_dir = tmp_path / "local_mcp_agent"
    assert cli_main(["create", "agent", "local-mcp-bot", "Local MCP test", "-d", str(agent_dir), "--yes"]) == 0
    capsys.readouterr()
    assert cli_main(["add", "datasource", str(agent_dir), "--type", "sqlite", "--id", "local_items", "--path", str(db)]) == 0
    capsys.readouterr()

    state_dir = tmp_path / "mcp_state"
    assert cli_main(["start", "--dir", str(agent_dir), "--port", str(port), "--auth", "none", "--state-dir", str(state_dir)]) == 0
    start_out = json.loads(capsys.readouterr().out)
    assert start_out["started"] is True
    assert start_out["healthy"] is True
    assert start_out["mcp_url"] == f"http://127.0.0.1:{port}/mcp"
    assert "mcpServers" in start_out["claude_desktop_config"]

    assert cli_main(["status", "--state-dir", str(state_dir)]) == 0
    status_out = json.loads(capsys.readouterr().out)
    assert status_out["running"] is True

    assert cli_main(["stop", "--state-dir", str(state_dir)]) == 0
    stop_out = json.loads(capsys.readouterr().out)
    assert stop_out["stopped"] is True


def test_three_clouds_deploy_and_packaged_docs_cli(tmp_path: Path, capsys) -> None:
    import json
    from agentfrontier.cli import main as cli_main

    # 1. docs command returns packaged HTML browser URL & PDF guide
    assert cli_main(["docs"]) == 0
    docs_out = json.loads(capsys.readouterr().out)
    assert docs_out["browser_url"].startswith("file://")
    assert Path(docs_out["html_docs"]).exists()
    assert Path(docs_out["pdf_guide"]).exists()

    # 2. Deploy the same agent to AWS Bedrock & Google Cloud Vertex AI
    db = tmp_path / "cloud.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE accounts (id TEXT PRIMARY KEY, risk TEXT)")
        c.execute("INSERT INTO accounts VALUES ('A1', 'high')")

    agent_dir = tmp_path / "multi_cloud_agent"
    assert cli_main(["create", "agent", "cloud-bot", "Multi cloud test", "-d", str(agent_dir), "--yes"]) == 0
    capsys.readouterr()
    assert cli_main(["add", "datasource", str(agent_dir), "--type", "sqlite", "--id", "acct_db", "--path", str(db)]) == 0
    capsys.readouterr()

    # AWS Bedrock
    assert cli_main([
        "deploy", str(agent_dir),
        "--platform", "aws_bedrock",
        "--endpoint", "https://bedrock-agent.us-east-1.amazonaws.com",
        "--dry-run",
    ]) == 0
    aws_out = json.loads(capsys.readouterr().out)
    assert aws_out["platform"] == "aws_agent_sdk"
    assert "console.aws.amazon.com/bedrock" in aws_out["portal_url"]
    aws_manifest = json.loads(Path(aws_out["manifest_path"]).read_text(encoding="utf-8"))
    assert aws_manifest["aws_bedrock"]["service"] == "bedrock-agent"

    # Google Cloud Vertex AI
    assert cli_main([
        "deploy", str(agent_dir),
        "--platform", "google_cloud",
        "--endpoint", "https://us-central1-aiplatform.googleapis.com",
        "--dry-run",
    ]) == 0
    gcp_out = json.loads(capsys.readouterr().out)
    assert gcp_out["platform"] == "google_adk"
    assert "console.cloud.google.com/vertex-ai" in gcp_out["portal_url"]
    gcp_manifest = json.loads(Path(gcp_out["manifest_path"]).read_text(encoding="utf-8"))
    assert gcp_manifest["google_cloud"]["service"] == "aiplatform.googleapis.com"
