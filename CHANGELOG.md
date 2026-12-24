# Changelog

Versions follow semantic versioning. Each release names the spec tag it implements; see the spec's
[VERSIONING.md](https://github.com/devfrontierai/agentfrontier-spec/blob/main/VERSIONING.md).

## Unreleased

## 0.6.4 (2026-12-24): Cross-RG Container Apps Reuse, Local Studio UX & PDF/CLI Docs Polish

Implements **spec-v1.11.0**.

* **Cross-RG & Subscription-Wide Azure Container Apps Environment Reuse:** Added `list_azure_containerapp_envs()` and `_resolve_containerapp_env()` in `mcp_deploy.py` supporting `--containerapp-env-rg`, full ARM resource IDs, automatic cross-RG discovery, subscription-wide fallback when the target resource group has no environment, quota-exceeded (`MaxNumberOfGlobalEnvironmentsInSubExceeded`) guidance, and cleanup protection (`pre_existing_envs`) so shared environments are never deleted.
* **Wizard Container Apps Environment Selection:** In Step 3 (Azure), the wizard now lists existing Container Apps Environments in the subscription and defaults to reusing one.
* **Local Studio Web App & Wizard UX:** Skipped unnecessary auth prompt in `local` mode, added Model/Database/MCP header badges, welcome card with clickable quick-query chips, Agent Trace, and AgentFrontier™ branding, links, and local-agent disclaimer.
* **Documentation & PDF Fix:** Fixed dark-slate code block rendering in `AgentFrontier_Quick_Developer_Guide.pdf`, added `agentfrontier docs --open --pdf`, and documented local doc commands in `agentfrontier --help`.

## 0.6.3 (2026-12-23): Knowledge-Graph Core MCP Tools/CLI, Entra ID Foundry Auth & Clean Packaging

Implements **spec-v1.11.0**.

* **Knowledge-Graph Core MCP Tools & CLI Commands:** Added `build_knowledge_graph`, `extract_metadata`, `get_lineage`, `get_lineage_graph`, `get_classifications`, `get_labels`, `get_policies`, and `transform_metadata` (`openlineage`, `datahub`, `openmetadata`, `opa`, `focus`, `ocsf`, `otel`), plus CLI commands `kg-build`, `lineage`, `classify`, `labels`, `policies`, and `transform` (all metadata-dependent calls read from the Knowledge Graph).
* **Microsoft Foundry Entra ID Auth & Azure Provisioning:** Added `ProjectManagedIdentity` Foundry Project Connections, `Standard_B1ms` free-tier region discovery, RBAC Key Vault role assignment, auto-provisioned Storage Account, `az rest --method PUT` Container App deployment, strict dependency-ordered cleanup, and live progress heartbeats.
* **Wizard UX & Packaging:** Added Ctrl+C graceful exit confirmation + state preservation, Step 1->2->3 recreation on resume after cleanup, removed AWS option from `create_any_agent` wizard (marked AWS Bedrock as Coming Soon in docs/PDF), and excluded video/temp files from packaging.

## 0.6.2 (2026-12-22): Google Cloud Playbook + Cloud Run MCP, Resume/Cleanup & Updated Docs

Implements **spec-v1.11.0**.

* **Google Cloud End-to-End Deployment (`AgentFrontier.deploy`):** Added 1-to-1 Cloud Run MCP deployment (`banking-loan-agent-mcp`) with GCP Metadata Server + Secret Manager resolution (`roles/secretmanager.secretAccessor`), OpenAPI REST bridge (`/tools/*`), and Dialogflow CX Conversational Agent + OpenAPI Tool + Generative Playbook (`startPlaybook`).
* **Wizard Resume & Step-by-Step Cloud Cleanup:** Added `.wizard_state.json` resume support, automatic Cloud SQL firewall (`0.0.0.0/0`) authorization, and step-by-step cloud cleanup (Remote Agent, Cloud Run/Container App MCP, and sample/provisioned PostgreSQL + Secret Manager/Key Vault secrets while preserving user-owned datasources) with automatic state reset.
* **Updated Docs & Quick Developer Guide PDF:** Added Microsoft Foundry + GCP examples, Resume/Delete lifecycle docs, and uninstall/upgrade instructions (`pip uninstall -y agentfrontier` + `pip install --upgrade`).

## 0.6.1 (2026-12-18): 3-Cloud Support (Foundry, AWS Bedrock, Google Cloud) & Packaged Docs

Implements **spec-v1.11.0**.

* **3-Cloud Support:** Added `AWSBedrockDeployer` (`aws_bedrock` / `aws_agent_sdk`), `GoogleCloudDeployer` (`google_cloud` / `google_adk`), and `AgentPlatform.normalize(...)` across SDK, CLI, and Wizard alongside `MicrosoftFoundryDeployer`.
* **Packaged Documentation & `agentfrontier docs`:** Bundled complete HTML documentation (`agentfrontier/docs/index.html`) and Quick Developer Guide PDF inside the Python wheel/tarball, with `agentfrontier docs [--open]` returning the local browser URL.

## 0.6.0 (2026-12-17): Agentic Orchestration, Governed 1-to-1 MCP, Semantic Cache & Developer CLI

Implements **spec-v1.11.0**.

* **Agentic Framework & Multi-Platform Factory:** `AgentFactory` and `MultiAgentOrchestrator` supporting Microsoft Foundry, LangGraph, Google ADK, and AWS Agent SDK, with `FoundryMemoryManager` and `FoundryCacheStore`.
* **Knowledge Graph NL2SQL & Hybrid Semantic Cache:** `MetadataKnowledgeGraph`, `HybridSemanticMatcher` (TF-IDF + character n-grams + canonical concepts), and `GovernedSessionSQL` policy rewriting.
* **1-to-1 Dedicated MCP Server & Local MCP (`start` / `stop` / `status`):** `agentfrontier deploy-mcp`, `agentfrontier deploy`, `agentfrontier uninstall`, and local MCP server management for Claude Desktop and AI tools.
* **Interactive CLI, Wizard & 12 PostgreSQL Sample DBs:** `scripts/agentfrontier.bat`/`.sh`, `agentfrontier wizard`, `sampleagents/create_any_agent.bat`/`.sh`, HTML documentation (`docs/index.html`), and Quick Developer Guide PDF (`docs/AgentFrontier_Quick_Developer_Guide.pdf`).
* **Tags from more sources (spec-v1.11.0):** PostgreSQL security labels, Oracle 23ai annotations, SQL Server
  sensitivity classifications and OpenMetadata tags arrive as `tag` records in the governance aspect.
* **Databricks SQL** (spec-v1.10.0): the `databricks_sql` definition reads Databricks through a SQL warehouse with
  `databricks-sql-connector` (new extra `databricks`): keys, tags, grants, view definitions, ad hoc queries and
  samples, plus lineage and usage from system tables when readable. `agentfrontier-capabilities` maps the
  `databricks_sql` source type to sqlglot's `databricks` dialect.
* **PyPI.** `agentfrontier` 0.5.0, `agentfrontier-capabilities` 0.1.0 and `agentfrontier-synth` 0.1.0 are on PyPI,
  and every release from now on goes there too. The `pypi` job uploads the GitHub release's own files after
  checking them against `SHA256SUMS`, and a run from `main` with `pypi_tag` uploads an existing release
  ([docs/releasing.md](docs/releasing.md)).

## 0.5.0 (2026-12-09): plan phase 5 slice and phase 6 synth

Implements **spec-v1.9.0**.

The first published release: it also carries everything listed under 0.4.0, which was never published.

* **Releases.** A version tag `vX.Y.Z` made by `scripts/release.py` publishes a GitHub release with the wheel and
  sdist of the core and both extensions, `SHA256SUMS` and the changelog section as notes
  ([docs/releasing.md](docs/releasing.md)). PyPI follows once it is set up.
* **Fix (`agentfrontier-capabilities`):** `validate_sql` warns again about a bare `JOIN` without `ON` or `USING`.
  sqlglot 30.28 and later parse it as a `CROSS JOIN`, so the warning had stopped; a written `CROSS JOIN` still
  passes.
* **`agentfrontier-capabilities` and `agentfrontier-synth`** need `agentfrontier>=0.5.0` (they use
  `agentfrontier.provenance`).

* **Cancelling a run.** `af.run(config, listener, cancellation)` with a `Cancellation`: `cancel()` from another
  thread stops the run between steps and interrupts the statement in flight, and the report is `CANCELLED` (no
  checkpoint commit, no run-health verdict). `EngineSession.interrupt()` does the interrupting: the driver's cancel
  (psycopg, oracledb, SQLite, pyodbc) or, on MySQL, `KILL QUERY` from a second connection. MySQL 5.6 ignores
  `KILL QUERY` while it reads information_schema, so a statement still running 5 s later has its connection killed;
  the session reconnects. Before, nothing stopped a crawl stuck in one query.
* **Statement timeouts.** The connection option `statementTimeoutSeconds` sets the timeout of operations that set
  none (before the definition's `session.timeoutSeconds`). On MySQL the timeout now works everywhere:
  `max_execution_time` (5.7.8 and later), `max_statement_time` (MariaDB), else a timer as on MySQL 5.6, with the
  same 5 s escalation. Before, MySQL 5.6 and MariaDB had no timeout at all.

* **Fix (governance):** superuser status now holds only on the source that reported it. Before, a superuser of one
  source passed the native-grant check on every source, and a later principal record of the same name from another
  source replaced the first one's superuser flag.

* **Fix (`agentfrontier-capabilities`):** `dq.to_sql(rule, dialect)` quotes names and strings the way the source does
  (backticks for MySQL and its kin, BigQuery, Databricks, Spark and Hive). Before, it always used ANSI double quotes,
  so every check on a mixed-case MySQL schema failed with error 1064. Reserved words are quoted everywhere.

* **Core:** `agentfrontier.cache` (the semantic cache contract: keys over scope and versions, mandatory
  revalidation, invalidation by change and policy events, `MemoryCacheStore`) and `agentfrontier.provenance`
  (artifact manifests).
* **`agentfrontier-capabilities` 0.1.0** (new distribution, `extensions/capabilities`): the LLM provider protocol
  and clients (Anthropic, OpenAI, Azure OpenAI, Gemini, OpenAI-compatible; moved from Avero), `validate_sql`,
  NL-to-SQL with context assembly, one repair and guarded execution, `evaluate` with a labelled retail set (results
  compared allowing extra columns), data-quality rules with SQL, dbt, Great Expectations and Soda output, dbt
  generation, Business Context Graph v2 proposals, capability profiles.
* **Notebooks** (`agentfrontier_capabilities.notebook`): typed cells, `.ipynb` round trip with authorship and
  hashes, the guarded `query()` prelude, Markdown reports.
* **`agentfrontier-synth` 0.1.0** (new distribution, `extensions/synth`): schema-driven synthetic data with
  foreign-key integrity, scenarios and rules; masking and tokenization operators; validation, k-anonymity,
  leakage and distribution checks; CSV, JSON Lines and SQL export with a manifest.

## 0.4.0 (never published; part of 0.5.0): plan phase 3

Implements **spec-v1.5.0**.

* **Graphs** (`agentfrontier.graph`): `MemoryGraphStore` and `JsonGraphStore` with `neighborhood`, `traversal`,
  `snapshot`, `close_missing` and `as_of`; a mandatory access filter (`ALLOW_ALL`, or `policy_access(pdp, ...)` from
  any policy decision point) that also stops traversal through hidden nodes; `GraphBuilder` for the asset, lineage,
  authority, quality and audit graphs with provenance and validity intervals (tombstones close nodes, history kept);
  the `graph` sink.
* **Translators** (`agentfrontier.translators`): OpenLineage, OpenMetadata, DataHub, OPA, OTLP logs, FOCUS and OCSF,
  pure and deterministic, with the spec's vectors.
* **Sinks:** `openlineage` (checked against Marquez 0.50: events accepted, column lineage served back), `datahub`,
  `openmetadata` (looks tables up by FQN for lineage), `opa`, `otlp`, `focus`, `ocsf`, and `kafka` (checked against
  Redpanda; `kafka` extra).
* **dbt projects:** the `dbt` definition and the files engine's `document` operation.

## 0.3.0: plan phase 1

Implements **spec-v1.4.0**.

* **Incremental runs.** `incremental` in pipelines (`--incremental <dir>` on the command line): checkpoints
  (`FileCheckpointStore`, `MemoryCheckpointStore`), change detection by `eventId` with `upsert`, `delete` and
  `tombstone` events, coverage per producer and scope (a failing scope or operation never tombstones what it could
  not read; a vanished container takes its contents with it), `watermark` and `delta_token` operations with boundary
  deduplication, reconciliation runs (`full`, `reconcileEvery`), commit only after a run that did not fail.
* **Object storage.** The files engine on S3 (and S3-compatible stores), ADLS Gen2 and GCS: definitions `s3`,
  `adls`, `gcs`, ranged reads capped by `maxBytes`, Avro header schemas, Parquet footers (`parquet` extra), object
  tags, metadata and ACLs. `local_files` lists Avro and Parquet files too.
* **Cloud credentials** with the standard library only: SigV4 signing (checked against AWS's published vectors), STS
  AssumeRole, profiles; Entra ID client credentials (`azure_service_principal`), managed identity, and Google
  service account JWTs (RS256, pure Python). HTTP definitions can ask for SigV4 signing.
* **Data platforms.** `bigquery` and `databricks` definitions; `snowflake` query history as usage. Template filter
  `toEpochMs`.
* **Sinks.** `csv`, `parquet` (extra) and `partitionBy` for `jsonl`, `csv` and `parquet`.
* **Observability.** `run_health` (`quality_result` records about the run), retried requests in the run report,
  OpenTelemetry spans (`otel` extra).
* **Parsed lineage.** `lineage={"parse": True}`: column lineage from view SQL with `sqlglot` (`lineage` extra),
  `assertion: parsed` and a confidence per record.
* The capability registry reports incremental modes (`watermark`, `delta_token`, `full_diff`).

## 0.2.x (plan phase 2: governance)

Implements **spec-v1.3.0**.

* **Policy enforcement.** `agentfrontier.governance`: the decision contract (`Decision`), the built-in `RulePDP`
  (ordered rules, deny overrides allow, fail closed for `write` / `delete` / `execute`, optional native-grant
  checks), `OpaPDP`, `CombinedPDP` and `FailClosedPDP`. Pipelines decide every operation and sample before it
  runs and every record before it reaches a sink; obligations `mask`, `drop_fields`, `filter_rows`,
  `limit_rows`, `approval` and `audit` are applied, and anything else denies. `af.open(conn, governance=...)`
  returns a `GovernedSession` for the pull API (`PolicyDenied` / `ApprovalRequired`).
* **Masking at read time** for samples, pipeline rows and `query()` results: `redact`, `null`, `hash` (salted
  SHA-256) and `partial`, by field name or classification label.
* **Classification.** `RuleClassifier` with the spec's 16 built-in rules over field names, comments and sample
  values; `label` records with engine, rule version, confidence and evidence (`assertion: inferred` in the raw
  stream); `reconcile` with the four modes and inspectable conflicts.
* **Authority graph.** `AuthorityGraph`: effective grants through groups, `PUBLIC` and scoped delegations, with
  the path that explains each; `who_can`, `relationships()` and `export()` for Evia.
* **Audit trail.** `AuditLog`: hash-chained `audit_event` records per run, the manifest in `run.json`
  (`report.audit`), an optional HMAC signature, and `verify` / `verify_directory`.
* **Identity sources** (experimental): `entra_id`, `google_directory`, `okta`, with group memberships
  (`member_of` relationships, read by the authority graph) and app assignments.
* **`forEach` operations** in the engine: one execution per record of another operation (spec-v1.3.0).
* **CLI:** `extract --policy --subject --purpose --classify --audit`, `policy-decide`, `audit-verify`,
  `authority`; `query` and `sample` take `--policy`, `--subject`, `--purpose` and `--classify`.
* Pipeline JSON `governance` block; `RunReport.policy` and `RunReport.audit`; error code `POLICY_DENIED`.
* `yaml` extra for YAML rules files.
* Without a `governance` block, output is unchanged.

## 0.2.0 (unreleased)

Implements **spec-v1.1.0**.

* **Raw-stream events.** `PipelineConfig(envelope=True, tenant_id=...)`, pipeline JSON `"envelope": true,
  "tenantId": ...` and CLI `extract --envelope --tenant <id>` wrap every record in an `Event` with a deterministic
  `eventId`, a stable `nativeObjectId`, its raw-stream family and category, and run provenance. The envelope is off
  by default, so existing pipelines and consumers are unchanged.
* **Capability registry.** `AgentFrontier.capabilities(type)` and CLI `capabilities <type>` list what a connector can
  read, derived from its operations plus an optional `capabilities` block in the definition.
* **Spec moved** to its own repository, [agentfrontier-spec](https://github.com/devfrontierai/agentfrontier-spec).
  `scripts/sync_spec.py --ref <tag>` refreshes the vendored copy from a tag and records it in `scripts/spec.lock`.
* Entity model v2 is packaged: 18 new entities, 5 new aspects and a category on every entity, plus `streams.json`
  and the JSON Schemas under `spec/schemas/`. No connector emits the new entities yet.
* `AgentFrontier.streams` (the `StreamCatalog`), `EntityModel.category_of` and `EntityModel.spec_version`.
* CI on Python 3.10-3.13 (Linux) and 3.12 (Windows), a spec-pin check, a check that the core still has no runtime
  dependencies, and a PyPI Trusted Publishing workflow for `v*` tags.
* `jsonschema` added to the `dev` extra (tests only).

## 0.1.0

First Python edition: a port of the Java reference implementation that passes the same conformance cases.
