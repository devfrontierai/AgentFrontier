"""``agentfrontier <command> [arguments] [options]``. Results go to standard output as JSON, logs to standard error,
so the CLI composes with anything. Exit code 0 on success, 1 on failure, 2 on bad usage."""

from __future__ import annotations

import logging
import shlex
import sys
from pathlib import Path
from typing import Any

if __package__ in (None, ""):
    _src_root = str(Path(__file__).resolve().parents[1])
    if _src_root not in sys.path:
        sys.path.insert(0, _src_root)
    __package__ = "agentfrontier"

from . import json_util as J
from .definitions import DefinitionRegistry
from .errors import AgentFrontierError
from .governance import AuthorityGraph, Governance, RulePDP, verify_directory
from .model import ConnectionConfig, QueryRequest, Scope
from .pipeline import PipelineConfig, RunReport
from .sdk import AgentFrontier

USAGE = """AgentFrontier: one engine per protocol, one JSON file per source.

Usage: agentfrontier <command> [arguments] [options]

Commands
  definitions                         list source definitions
  describe <type>                     properties, auth methods, hierarchy and operations of a definition
  capabilities <type>                 what a definition can read: entity, aspect, raw-stream category, limits
  validate [file...]                  check definitions (all, or the given files), connections or pipelines
  test <connection.json>              connect, detect the version, run the test operation
  extract <connection.json>           extract to sinks
      --aspects metadata,lineage,...  what to extract (default metadata)
      --sink jsonl:<dir> | csv:<dir> | parquet:<dir> | json:<file> | console | <sink.json>
                                      (repeatable; default console)
      --partition-by tenant,source,category   folders per value for jsonl, csv and parquet sinks
      --parallelism N  --page-size N  --batch-size N
      --envelope [--tenant <id>]      write raw-stream events instead of plain records
      --incremental <dir>             emit only changes and tombstones since the last run; checkpoints in <dir>
                                      (turns the envelope on)  [--full] [--reconcile-every N]
      --run-health                    end with quality_result records about the run
      --parse-lineage                 add column lineage parsed from view SQL (pip install "agentfrontier[lineage]")
      --tracing                       OpenTelemetry spans (pip install "agentfrontier[otel]")
      --policy <rules.json>           decide every read with these rules (deny, mask, filter ...)
      --subject <id>  --purpose <p>   who the run acts for, and why (for the policy and the audit trail)
      --classify                      label fields with the built-in classifiers (names, comments, samples)
      --audit [--audit-key-env VAR]   write hash-chained audit events; sign the manifest with $VAR
  run <pipeline.json>                 run a pipeline file
  query <connection.json> "<sql>"     read-only query  [--max-rows N] [--scope level=value,...]
  sample <connection.json> <dataset>  first rows of a dataset [--scope level=value,...] [--limit N]
                                      query and sample also take --policy, --subject, --purpose, --classify
  policy-decide --rules <rules.json> [request.json]   decide one policy request (stdin when no file)
  audit-verify <dir> [--key-env VAR]  check the audit hash chain a jsonl sink wrote, against run.json
  authority <dir>                     effective grants from an extraction's principals, grants, delegations
      --principal <name>              one principal's (or agent's) effective grants, with their paths
      --who-can <PRIVILEGE>:<resource>  who holds a privilege on a resource (dotted name, globs allowed)
      (neither)                       the whole graph: {"nodes": [...], "edges": [...]}
  agent <subcommand>                  scaffold, orchestrate (single/multi), run, and deploy AI agents
      templates                       list architecture templates and supported platforms
      init <dir> --name <n>           create agent.spec.json, policy.json, and run.py from a template
          [--template single-analyst|multi-reconciler|multi-pipeline] [--platform microsoft_foundry]
          [--mode single|multi] [--llm-provider mock|foundry|openai|claude|gemini] [--model <m>]
          [--project <name>] [--endpoint <url>]
      add-source <dir> --id <id> --type <sqlite|postgresql|...> [--path ...] [--host ...] [--database ...]
          [--port 5432] [--user ...] [--password "${akv:secret}"] [--sslmode require]
      add-role <dir> --name <n> --role "<keywords>" --instructions "<prompt>"
      run <dir> "<question>" [--actor <id>] [--actor-role <role>] [--thread <tid>]
      deploy <dir> [--env dev|staging|prod] [--endpoint <url>] [--api-key <token>]
          [--mcp-url <url>] [--mcp-connection-id <id>] [--keyvault-url <url>] [--dry-run]
  start [--dir <agent_dir>] [--connection <conn.json> ...] [--policy <policy.json>] [--host 127.0.0.1] [--port 8000] [--auth none|api_key|entra|multi]
  stop                                stop the running local AgentFrontier MCP server
  status                              check status of the local AgentFrontier MCP server
  docs [--open] [--pdf]               print local browser URL for HTML docs or Quick Guide PDF; --open launches it
  wizard                              interactive 3-step wizard: pick sample DBs, design agent + governance, and deploy
  create agent <name> <description> [-t <template>] [-auth entra|api_key|oauth2|none]
      [--agent-type conversational|autonomous] [-d <dir>]
  create sample-db --domain <domain> [--host <h>] [--port 5432] [--user <u>] [--password <pw>] [--database <db>]
      [--cloud azure] [--resource-group <rg>] [--server-name <name>] [--project <dir>]
  sample-db-domains                   list supported PostgreSQL sample database domains
  add datasource <dir> --type postgresql [--connection-config <file>] [--keyvault-url <url>] [--password-secret <s>]
  delete datasource <dir> --id <id1> [--id <id2> ...]
  add task <dir> "<english spec>"     or --file <spec_file> (auto-plans single vs multi-agent orchestration)
  add governance <dir> [--policy <file.json> | --policy-endpoint <url>]
  deploy-mcp <dir> --resource-group <rg> [--acr-name <acr>] [--containerapp-env <env>] [--containerapp-env-rg <rg>] [--dry-run]
  deploy <dir> [--platform microsoft_foundry|...] [--env dev|staging|prod] [--endpoint <url>]
      [--resource-group <rg>] [--acr-name <acr>] [--containerapp-env <env>] [--containerapp-env-rg <rg>] [--dry-run]
  uninstall <dir> [--endpoint <url>] [--api-key <key>] [--resource-group <rg>] [--delete-local] [--dry-run]

Options
  --definitions <dir>                 extra definitions or overlays (repeatable)
  --drivers <dir>                     Java edition only (JDBC driver jars); accepted and ignored here

Local Documentation
  agentfrontier docs --open           open interactive HTML documentation in your default browser
  agentfrontier docs --open --pdf     open the Quick Developer Guide PDF
  agentfrontier docs                  print local file paths and browser URLs as JSON
"""


class _Usage(Exception):
    pass


def _err(s: str) -> None:
    sys.stderr.write(s + "\n")
    sys.stderr.flush()


def _print(o: Any) -> None:
    sys.stdout.write(J.pretty(o) + "\n")
    sys.stdout.flush()


def _need(p: list[str], i: int, what: str) -> str:
    if len(p) <= i:
        raise _Usage("missing " + what + " (see --help)")
    return p[i]


def _int_opt(opts: dict[str, list[str]], key: str) -> int:
    v = opts.get(key)
    if v is None:
        return 0
    try:
        return J.parse_int(v[0])
    except ValueError:
        raise _Usage("--" + key + " needs a whole number, got '" + v[0] + "'") from None


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
        except Exception:  # noqa: BLE001
            pass
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr, format="%(levelname)s %(name)s: %(message)s")
    args = list(sys.argv[1:] if argv is None else argv)
    if not args:
        if sys.stdin is not None and sys.stdin.isatty():
            return _interactive_shell()
        sys.stdout.write(USAGE)
        return 2
    if "--help" in args or "-h" in args:
        sys.stdout.write(USAGE)
        return 0
    opts: dict[str, list[str]] = {}
    positional: list[str] = []
    i = 0
    while i < len(args):
        a = args[i]
        if a.startswith("--") or (a.startswith("-") and len(a) > 1 and not a[1].isdigit()):
            key = a.lstrip("-")
            if i + 1 < len(args) and not (
                args[i + 1].startswith("--")
                or (args[i + 1].startswith("-") and len(args[i + 1]) > 1 and not args[i + 1][1].isdigit())
            ):
                value = args[i + 1]
                i += 1
            else:
                value = "true"
            opts.setdefault(key, []).append(value)
        else:
            positional.append(a)
        i += 1
    if "drivers" in opts:
        _err("note: --drivers is used by the Java edition only (JDBC jars); the Python edition loads DB-API "
             "drivers installed with pip and ignores it")
    try:
        af = AgentFrontier(definitions=[Path(d) for d in opts.get("definitions", [])])
        if not positional:
            raise _Usage("missing command (see --help)")
        cmd = positional.pop(0)
        if cmd == "definitions":
            return _definitions(af)
        if cmd == "describe":
            return _describe(af, _need(positional, 0, "type"))
        if cmd == "capabilities":
            _print([r.to_json() for r in af.capabilities(_need(positional, 0, "type"))])
            return 0
        if cmd == "validate":
            return _validate(af, positional)
        if cmd == "test":
            return _test(af, _connection(_need(positional, 0, "connection file")))
        if cmd == "extract":
            return _extract(af, _need(positional, 0, "connection file"), opts)
        if cmd == "run":
            cfg = PipelineConfig.from_file(_need(positional, 0, "pipeline file"))
            return _report(af.run(cfg, lambda e, d: _err("[" + e + "] " + J.write(d))))
        if cmd == "query":
            return _query(af, _connection(_need(positional, 0, "connection file")), _need(positional, 1, "sql"),
                          opts)
        if cmd == "sample":
            return _sample(af, _connection(_need(positional, 0, "connection file")), _need(positional, 1, "dataset"),
                           opts)
        if cmd == "policy-decide":
            return _policy_decide(opts, positional)
        if cmd == "audit-verify":
            return _audit_verify(_need(positional, 0, "output directory"), opts)
        if cmd == "authority":
            return _authority(_need(positional, 0, "output directory"), opts)
        if cmd == "agent":
            return _agent_cmd(positional, opts)
        if cmd == "create":
            return _create_cmd(positional, opts)
        if cmd == "add":
            return _add_cmd(positional, opts)
        if cmd == "delete":
            return _delete_cmd(positional, opts)
        if cmd == "deploy-mcp":
            return _deploy_mcp_cmd(positional, opts)
        if cmd == "deploy":
            return _deploy_cmd(positional, opts)
        if cmd == "uninstall":
            return _uninstall_cmd(positional, opts)
        if cmd == "sample-db-domains":
            from .agents.sample_dbs import list_sample_domains

            _print(list_sample_domains())
            return 0
        if cmd == "start":
            return _start_cmd(positional, opts)
        if cmd == "stop":
            return _stop_cmd(opts)
        if cmd == "status":
            return _status_cmd(opts)
        if cmd == "docs":
            return _docs_cmd(opts)
        if cmd in ("kg-build", "lineage", "classify", "labels", "policies", "transform"):
            return _kg_core_cmd(af, cmd, positional, opts)
        if cmd == "wizard":
            from .agents.wizard import run_agent_wizard

            run_agent_wizard()
            return 0
        if cmd in ("shell", "prompt"):
            return _interactive_shell()
        _err("unknown command '" + cmd + "'\n")
        sys.stderr.write(USAGE)
        return 2
    except _Usage as e:
        _err(str(e))
        return 2
    except AgentFrontierError as e:
        _err(e.code + ": " + e.message)
        return 1
    except Exception as e:  # noqa: BLE001
        _err("error: " + type(e).__name__ + ": " + str(e))
        return 1


def _connection(file: str) -> ConnectionConfig:
    return ConnectionConfig.from_file(file)


def _definitions(af: AgentFrontier) -> int:
    out = []
    for d in af.list_definitions():
        out.append({"id": d.id, "name": d.name, "protocol": d.protocol, "category": d.category, "status": d.status,
                    "auth": d.auth, "from": af.definitions.origin(d.id)})
    _print(out)
    return 0


def _describe(af: AgentFrontier, type_: str) -> int:
    d = af.definitions.get(type_)
    auth = []
    for m in af.auth_methods(d):
        auth.append({"id": m.id, "name": m.name,
                     "fields": [J.jstr(f.key) + ("" if f.required else "?") + (" (secret)" if f.secret else "")
                                for f in m.fields]})
    n = {"id": d.id, "name": d.name, "protocol": d.protocol, "category": d.category, "status": d.status,
         "description": d.description, "properties": [f.to_dict() for f in d.properties],
         "options": [f.to_dict() for f in d.options], "auth": auth,
         "hierarchy": [lv.to_dict() for lv in d.hierarchy],
         "operations": {k: J.jstr(J.text(v, "entity")) + " @ " + J.text(v, "scope", "source")
                        for k, v in d.operations.items()},
         "overlays": J.deep_copy(d.raw.get("overlays"))}
    _print(n)
    return 0


def _validate(af: AgentFrontier, files: list[str]) -> int:
    problems: list[str] = []
    if not files:
        problems.extend(af.definitions.validate_all())
    for f in files:
        try:
            n = J.loads_first(Path(f).read_text(encoding="utf-8"))
            if not isinstance(n, dict):
                raise AgentFrontierError.invalid_config("not a JSON object")
            if "overlay" in n:
                if af.definitions.find(J.as_text(n["overlay"])) is None:
                    problems.append(f + ": overlay for unknown definition")
            elif "protocol" in n or "extends" in n:
                reg: DefinitionRegistry = af.definitions
                reg.add(n, f)
                problems.extend(f + ": " + p for p in DefinitionRegistry.validate(reg.get(J.as_text(n.get("id")))))
            elif "sinks" in n:
                p = PipelineConfig.from_json(n, Path(f).absolute().parent)
                problems.extend(f + ": " + x for x in af.validate(p.connection))
            else:
                problems.extend(f + ": " + x for x in af.validate(ConnectionConfig.from_json(n)))
        except AgentFrontierError as e:
            problems.append(f + ": " + e.message)
        except Exception as e:  # noqa: BLE001
            problems.append(f + ": " + str(e))
    _print({"ok": not problems, "problems": problems})
    return 0 if not problems else 1


def _test(af: AgentFrontier, c: ConnectionConfig) -> int:
    t = af.test(c)
    _print(t.to_dict())
    return 0 if t.ok else 1


def _sink_spec(s: str) -> dict:
    if s.endswith(".json") and Path(s).exists():
        try:
            return J.loads_first(Path(s).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise AgentFrontierError.invalid_config("cannot read sink file " + s) from None
    colon = s.find(":")
    if colon < 0:
        return {"type": s}
    return {"type": s[:colon], "path": s[colon + 1:]}


def _extract(af: AgentFrontier, file: str, opts: dict[str, list[str]]) -> int:
    sinks = [_sink_spec(s) for s in opts.get("sink", ["console"])]
    if "partition-by" in opts:
        for s in sinks:
            if J.text(s, "type") in ("jsonl", "csv", "parquet"):
                s["partitionBy"] = [k.strip() for k in opts["partition-by"][0].split(",") if k.strip()]
    aspects = opts["aspects"][0].split(",") if "aspects" in opts else ["metadata"]
    incremental: dict = {}
    if "incremental" in opts:
        incremental = {"checkpoints": str(Path(opts["incremental"][0]).absolute()), "full": _flag(opts, "full"),
                       "reconcileEvery": _int_opt(opts, "reconcile-every")}
    p = PipelineConfig(_connection(file), aspects, None, None, sinks, _int_opt(opts, "page-size"),
                       _int_opt(opts, "batch-size"), _int_opt(opts, "parallelism"), _int_opt(opts, "sample-rows"),
                       envelope=_flag(opts, "envelope") or bool(incremental),
                       tenant_id=(opts.get("tenant") or [None])[0], governance=_governance_opts(opts),
                       incremental=incremental, run_health=_flag(opts, "run-health"),
                       lineage={"parse": True} if _flag(opts, "parse-lineage") else {},
                       tracing=_flag(opts, "tracing"))
    to_console = any(J.text(s, "type") == "console" for s in sinks)

    def listener(event: str, data: dict) -> None:
        if not to_console or event == "error":
            _err("[" + event + "] " + J.write(data))

    r = af.run(p, listener)
    if to_console:
        _err(J.write(r.to_map()))
        return 1 if r.status == "FAILED" else 0
    return _report(r)


def _flag(opts: dict[str, list[str]], key: str) -> bool:
    return key in opts and J.as_text(opts[key][0]).lower() == "true"


def _governance_opts(opts: dict[str, list[str]]) -> dict:
    """The pipeline ``governance`` block from --policy, --subject, --purpose, --classify, --audit."""
    g: dict = {}
    if "policy" in opts:
        g["policy"] = {"rules": str(Path(opts["policy"][0]).absolute())}
    for k in ("subject", "purpose"):
        if k in opts:
            g[k] = opts[k][0]
    if _flag(opts, "classify"):
        g["classify"] = True
    if _flag(opts, "audit"):
        g["audit"] = {"key": "${env:" + opts["audit-key-env"][0] + "}"} if "audit-key-env" in opts else True
    return g


def _governance(opts: dict[str, list[str]]) -> "Governance | None":
    g = _governance_opts(opts)
    if not g:
        return None
    return Governance.from_config(g, run_id="cli")


def _policy_decide(opts: dict[str, list[str]], positional: list[str]) -> int:
    if "rules" not in opts:
        raise _Usage("policy-decide needs --rules <file>")
    pdp = RulePDP.from_file(opts["rules"][0])
    text = Path(positional[0]).read_text(encoding="utf-8") if positional else sys.stdin.read()
    try:
        request = J.loads_first(text)
    except ValueError as e:
        raise AgentFrontierError.invalid_config("cannot parse the policy request: " + str(e)) from e
    d = pdp.decide(request)
    _print(d.to_json())
    return 0 if d.allowed else 1


def _audit_verify(directory: str, opts: dict[str, list[str]]) -> int:
    key = None
    if "key-env" in opts:
        import os
        key = os.environ.get(opts["key-env"][0])
        if key is None:
            raise AgentFrontierError.invalid_config("environment variable " + opts["key-env"][0] + " is not set")
    v = verify_directory(directory, key)
    _print(v.to_json())
    return 0 if v.ok else 1


def _authority(directory: str, opts: dict[str, list[str]]) -> int:
    g = AuthorityGraph.from_directory(directory)
    if "principal" in opts:
        _print([e.to_json() for e in g.effective(opts["principal"][0])])
    elif "who-can" in opts:
        priv, _, resource = opts["who-can"][0].partition(":")
        if not resource:
            raise _Usage("--who-can needs PRIVILEGE:resource")
        _print([e.to_json() for e in g.who_can(priv, resource)])
    else:
        _print(g.export())
    return 0


def _report(r: RunReport) -> int:
    _print(r.to_map())
    return 1 if r.status == "FAILED" else 0


def _scope(opts: dict[str, list[str]]) -> Scope:
    s = Scope.root()
    for spec in opts.get("scope", []):
        for part in spec.split(","):
            eq = part.find("=")
            if eq > 0:
                s = s.with_(J.jtrim(part[:eq]), J.jtrim(part[eq + 1:]))
    return s


def _query(af: AgentFrontier, c: ConnectionConfig, sql: str, opts: dict[str, list[str]]) -> int:
    with af.open(c, _governance(opts)) as s:
        r = s.query(QueryRequest(sql, _scope(opts), _int_opt(opts, "max-rows"), 0, []))
        _print(r.to_dict())
        return 0


def _sample(af: AgentFrontier, c: ConnectionConfig, dataset: str, opts: dict[str, list[str]]) -> int:
    with af.open(c, _governance(opts)) as s:
        limit = _int_opt(opts, "limit")
        rows = s.sample(_scope(opts), dataset, 10 if limit <= 0 else limit)
        _print([r.values for r in rows])
        return 0


def _agent_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.factory import AgentPlatform
    from .agents.templates import (
        TEMPLATES,
        add_role_to_spec,
        add_source_to_spec,
        build_from_spec,
        deploy_from_spec,
        init_agent_project,
    )

    sub = _need(positional, 0, "agent subcommand (templates|init|add-source|add-role|run|deploy)")
    if sub == "templates":
        _print({
            "templates": {k: {"description": v["description"], "mode": v["mode"], "strategy": v["strategy"],
                              "agents": [a["name"] for a in v["agents"]]} for k, v in TEMPLATES.items()},
            "platforms": [
                AgentPlatform.MICROSOFT_FOUNDRY,
                AgentPlatform.LANGGRAPH,
                AgentPlatform.GOOGLE_ADK,
                AgentPlatform.AWS_AGENT_SDK,
            ],
        })
        return 0

    if sub == "init":
        target_dir = _need(positional, 1, "target directory")
        name = (opts.get("name") or [Path(target_dir).name])[0]
        res = init_agent_project(
            target_dir,
            name=name,
            template=(opts.get("template") or ["single-analyst"])[0],
            platform=(opts.get("platform") or [AgentPlatform.MICROSOFT_FOUNDRY])[0],
            mode=(opts.get("mode") or [None])[0],
            llm_provider=(opts.get("llm-provider") or ["mock"])[0],
            llm_model=(opts.get("model") or [""])[0],
            project_name=(opts.get("project") or [None])[0],
            endpoint=(opts.get("endpoint") or [""])[0],
        )
        _print(res)
        return 0

    if sub == "add-source":
        spec_dir = _need(positional, 1, "agent directory or spec file")
        src_id = (opts.get("id") or [None])[0]
        src_type = (opts.get("type") or [None])[0]
        if not src_id or not src_type:
            raise _Usage("agent add-source requires --id and --type")
        props: dict[str, Any] = {}
        for k in ("path", "host", "database", "sslmode"):
            if k in opts:
                props[k] = opts[k][0]
        if "port" in opts:
            props["port"] = _int_opt(opts, "port")
        auth = None
        if "user" in opts or "password" in opts:
            auth = {
                "method": "username_password",
                "username": (opts.get("user") or [""])[0],
                "password": (opts.get("password") or [""])[0],
            }
        _print(add_source_to_spec(spec_dir, source_id=src_id, source_type=src_type, properties=props, auth=auth))
        return 0

    if sub == "add-role":
        spec_dir = _need(positional, 1, "agent directory or spec file")
        r_name = (opts.get("name") or [None])[0]
        r_role = (opts.get("role") or [None])[0]
        r_inst = (opts.get("instructions") or [None])[0]
        if not r_name or not r_role or not r_inst:
            raise _Usage("agent add-role requires --name, --role, and --instructions")
        _print(add_role_to_spec(spec_dir, name=r_name, role=r_role, instructions=r_inst))
        return 0

    if sub == "run":
        spec_dir = _need(positional, 1, "agent directory or spec file")
        question = _need(positional, 2, "question")
        _af, target = build_from_spec(spec_dir)
        actor = (opts.get("actor") or ["cli-user"])[0]
        role = (opts.get("actor-role") or ["user"])[0]
        tid = (opts.get("thread") or [None])[0]
        res = target.run(question, thread_id=tid, actor_id=actor, actor_role=role)
        if hasattr(res, "final_output"):
            first = res.agent_results[0]
            _print({
                "strategy": res.strategy,
                "agent_name": first.agent_name,
                "platform": first.platform,
                "thread_id": res.thread_id,
                "output": res.final_output,
                "diagnostics": first.diagnostics,
            })
        else:
            _print({
                "agent_name": res.agent_name,
                "platform": res.platform,
                "thread_id": res.thread_id,
                "output": res.output,
                "diagnostics": res.diagnostics,
            })
        return 0

    if sub == "deploy":
        spec_dir = _need(positional, 1, "agent directory or spec file")
        dep = deploy_from_spec(
            spec_dir,
            platform=(opts.get("platform") or [None])[0],
            environment=(opts.get("env") or ["dev"])[0],
            endpoint=(opts.get("endpoint") or [None])[0],
            api_key=(opts.get("api-key") or [None])[0],
            mcp_url=(opts.get("mcp-url") or [None])[0],
            mcp_connection_id=(opts.get("mcp-connection-id") or [None])[0],
            keyvault_url=(opts.get("keyvault-url") or [None])[0],
            dry_run="dry-run" in opts,
        )
        out = dep.to_dict()
        out["portal_url"] = dep.metadata.get("portal_url", "")
        _print(out)
        return 0

    raise _Usage(f"unknown agent subcommand '{sub}'")


def _opt(opts: dict[str, list[str]], *keys: str, default: str | None = None) -> str | None:
    for k in keys:
        if k in opts and opts[k]:
            return opts[k][0]
    return default


def _prompt_if_missing(
    opts: dict[str, list[str]],
    keys: tuple[str, ...],
    prompt_text: str,
    *,
    default: str | None = None,
) -> str | None:
    val = _opt(opts, *keys)
    if val is not None:
        return val
    if "yes" not in opts and sys.stdin is not None and sys.stdin.isatty():
        suffix = f" [{default}]" if default else ""
        sys.stderr.write(f"{prompt_text}{suffix}: ")
        sys.stderr.flush()
        entered = sys.stdin.readline().strip()
        return entered or default
    return default


def _create_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.sample_dbs import create_postgres_sample_db
    from .agents.templates import add_datasource_from_config, init_agent_project

    sub = _need(positional, 0, "create target (agent | sample-db)")
    if sub == "agent":
        name = _need(positional, 1, "agent name")
        description = positional[2] if len(positional) > 2 else (_opt(opts, "description") or "")
        template = _prompt_if_missing(
            opts,
            ("template", "t"),
            "Template (single-analyst|multi-reconciler|multi-pipeline)",
            default="single-analyst",
        ) or "single-analyst"
        auth_mode = _prompt_if_missing(
            opts,
            ("auth",),
            "Agent auth (entra|api_key|oauth2|none)",
            default="entra",
        ) or "entra"
        agent_type = _prompt_if_missing(
            opts,
            ("agent-type", "type"),
            "Agent type (conversational|autonomous)",
            default="conversational",
        ) or "conversational"
        target_dir = _prompt_if_missing(
            opts,
            ("dir", "d"),
            "Project directory",
            default=name,
        ) or name
        platform = _opt(opts, "platform", default="microsoft_foundry") or "microsoft_foundry"
        res = init_agent_project(
            target_dir,
            name=name,
            description=description,
            template=template,
            platform=platform,
            auth_mode=auth_mode,
            agent_type=agent_type,
            mode=_opt(opts, "mode"),
            llm_provider=_opt(opts, "llm-provider", default="mock") or "mock",
            llm_model=_opt(opts, "model", default="") or "",
            project_name=_opt(opts, "project"),
            endpoint=_opt(opts, "endpoint", default="") or "",
        )
        _print(res)
        return 0

    if sub == "sample-db":
        domain = _opt(opts, "domain") or (positional[1] if len(positional) > 1 else None)
        if not domain:
            raise _Usage("create sample-db requires --domain <domain>")
        host = _opt(opts, "host", default="") or ""
        port = int(_opt(opts, "port", default="5432") or "5432")
        user = _opt(opts, "user", default="pgadmin") or "pgadmin"
        password = _opt(opts, "password", default="") or ""
        database = _opt(opts, "database")
        sslmode = _opt(opts, "sslmode", default="require") or "require"
        cloud = _opt(opts, "cloud")
        res = create_postgres_sample_db(
            domain,
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
            sslmode=sslmode,
            cloud=cloud,
            azure_resource_group=_opt(opts, "resource-group"),
            azure_server_name=_opt(opts, "server-name"),
            azure_location=_opt(opts, "location", default="centralus") or "centralus",
            keyvault_url=_opt(opts, "keyvault-url"),
            password_secret=_opt(opts, "password-secret"),
        )
        project_dir = _opt(opts, "project", "d", "dir")
        if project_dir:
            conn_cfg = res["connection_config"]
            props = dict(conn_cfg["properties"])
            props["user"] = conn_cfg["auth"]["username"]
            props["password"] = password or conn_cfg["auth"]["password"]
            add_datasource_from_config(
                project_dir,
                source_type="postgresql",
                source_id=f"{domain.replace('-', '_')}_db",
                properties=props,
                auth=conn_cfg["auth"],
            )
            res["registered_in_project"] = str(Path(project_dir).resolve())
        _print(res)
        return 0

    raise _Usage(f"unknown create target '{sub}'")


def _add_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.templates import (
        add_datasource_from_config,
        add_governance,
        analyze_task_and_orchestrate,
    )

    sub = _need(positional, 0, "add target (datasource | task | governance)")
    project_dir = _opt(opts, "dir", "d") or _need(positional, 1, "agent project directory")

    if sub == "datasource":
        source_type = _opt(opts, "type", default="postgresql") or "postgresql"
        props: dict[str, Any] = {}
        for k in ("host", "database", "user", "password", "sslmode", "path"):
            v = _opt(opts, k)
            if v is not None:
                props[k] = v
        if "port" in opts:
            props["port"] = _int_opt(opts, "port")
        res = add_datasource_from_config(
            project_dir,
            source_type=source_type,
            connection_config_path=_opt(opts, "connection-config", "connectionconfig", "config"),
            source_id=_opt(opts, "id"),
            properties=props or None,
            keyvault_url=_opt(opts, "keyvault-url"),
            password_secret=_opt(opts, "password-secret"),
        )
        _print(res)
        return 0

    if sub == "task":
        spec_file = _opt(opts, "file")
        task_text = positional[2] if len(positional) > 2 else _opt(opts, "task")
        res = analyze_task_and_orchestrate(
            project_dir,
            task_text=task_text,
            spec_file=spec_file,
        )
        _print(res)
        return 0

    if sub == "governance":
        policy_file = _opt(opts, "policy")
        policy_endpoint = _opt(opts, "policy-endpoint")
        if not policy_file and not policy_endpoint and len(positional) > 2:
            arg2 = positional[2]
            if arg2.startswith("http://") or arg2.startswith("https://"):
                policy_endpoint = arg2
            else:
                policy_file = arg2
        res = add_governance(
            project_dir,
            policy_file=policy_file,
            policy_endpoint=policy_endpoint,
        )
        _print(res)
        return 0

    raise _Usage(f"unknown add target '{sub}'")


def _delete_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.templates import delete_datasources

    sub = _need(positional, 0, "delete target (datasource)")
    if sub != "datasource":
        raise _Usage(f"unknown delete target '{sub}'")
    project_dir = _opt(opts, "dir", "d") or _need(positional, 1, "agent project directory")
    raw_ids = opts.get("id", []) + positional[2:]
    source_ids: list[str] = []
    for item in raw_ids:
        source_ids.extend(part.strip() for part in item.split(",") if part.strip())
    res = delete_datasources(project_dir, source_ids=source_ids)
    _print(res)
    return 0


def _docs_cmd(opts: dict[str, list[str]]) -> int:
    import webbrowser

    pkg_docs = Path(__file__).resolve().parent / "docs" / "index.html"
    repo_docs = Path(__file__).resolve().parents[2] / "docs" / "index.html"
    html_path = pkg_docs if pkg_docs.exists() else repo_docs
    pdf_path = html_path.parent / "AgentFrontier_Quick_Developer_Guide.pdf"
    browser_url = html_path.resolve().as_uri()
    pdf_url = pdf_path.resolve().as_uri() if pdf_path.exists() else ""
    if "open" in opts:
        target = pdf_url if ("pdf" in opts and pdf_url) else browser_url
        webbrowser.open(target)
    _print({
        "html_docs": str(html_path.resolve()),
        "browser_url": browser_url,
        "pdf_guide": str(pdf_path.resolve()) if pdf_path.exists() else "",
        "pdf_url": pdf_url,
    })
    return 0


def _start_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import start_local_mcp

    project_dir = _opt(opts, "dir", "d") or (positional[0] if positional else None)
    res = start_local_mcp(
        project_dir=project_dir,
        connections=opts.get("connection"),
        policy_file=_opt(opts, "policy"),
        host=_opt(opts, "host", default="127.0.0.1") or "127.0.0.1",
        port=int(_opt(opts, "port", default="8000") or "8000"),
        auth_mode=_opt(opts, "auth", default="none") or "none",
        api_key=_opt(opts, "api-key"),
        state_dir=_opt(opts, "state-dir"),
        foreground="foreground" in opts,
    )
    _print(res)
    return 0


def _kg_core_cmd(af: AgentFrontier, cmd: str, positional: list[str], opts: dict[str, list[str]]) -> int:
    if cmd == "policies":
        pol_path = _opt(opts, "policy")
        agent_dir = _opt(opts, "dir")
        if not pol_path and agent_dir:
            cand = Path(agent_dir) / "policy.json"
            if cand.exists():
                pol_path = str(cand)
        if pol_path:
            from .governance.policy import load_document

            doc = load_document(pol_path)
            _print({"policy_file": pol_path, "rules": doc.get("rules", doc) if isinstance(doc, dict) else doc})
            return 0
        if not positional:
            raise _Usage("policies requires --policy <file>, --dir <agent_dir>, or <connection_or_config.json>")

    if not positional:
        raise _Usage(f"{cmd} requires <connection.json> or <agent_dir>")
    target = positional[0]
    tpath = Path(target)
    cfg_file = (tpath / "config.json") if tpath.is_dir() else tpath
    import json as _json
    raw = _json.loads(cfg_file.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "data_sources" in raw:
        conns = [ConnectionConfig.from_json(c) for c in raw["data_sources"]]
    else:
        conns = [ConnectionConfig.from_json(raw)]
    src_id = _opt(opts, "source")
    conn = next((c for c in conns if not src_id or c.id == src_id), conns[0])
    kg = af.knowledge_graph(conn, build=True)
    ds = _opt(opts, "dataset") or ""
    if cmd == "kg-build":
        kg.build(force="force" in opts)
        _print({"source": conn.id, "datasets": len(kg.schema_catalog), "records": len(kg.records), "classifications": len(kg.classification_results)})
    elif cmd == "lineage":
        _print(kg.get_lineage_graph(dataset=ds) if "graph" in opts else kg.get_lineage(dataset=ds))
    elif cmd == "classify":
        _print(kg.get_classifications(dataset=ds))
    elif cmd == "labels":
        _print(kg.get_labels(dataset=ds))
    elif cmd == "policies":
        _print(kg.get_policies())
    elif cmd == "transform":
        fmt = _opt(opts, "format") or "openlineage"
        _print(kg.transform(fmt, dataset=ds))
    return 0


def _stop_cmd(opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import stop_local_mcp

    _print(stop_local_mcp(state_dir=_opt(opts, "state-dir")))
    return 0


def _status_cmd(opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import status_local_mcp

    _print(status_local_mcp(state_dir=_opt(opts, "state-dir")))
    return 0


def _deploy_mcp_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.templates import deploy_mcp_from_spec

    project_dir = _opt(opts, "dir", "d") or _need(positional, 0, "agent project directory")
    res = deploy_mcp_from_spec(
        project_dir,
        resource_group=_opt(opts, "resource-group"),
        acr_name=_opt(opts, "acr-name"),
        containerapp_env=_opt(opts, "containerapp-env"),
        containerapp_env_rg=_opt(opts, "containerapp-env-rg"),
        environment=_opt(opts, "env", default="prod") or "prod",
        keyvault_url=_opt(opts, "keyvault-url"),
        endpoint=_opt(opts, "endpoint"),
        dry_run="dry-run" in opts,
    )
    _print(res)
    return 0


def _docs_cmd(opts: dict[str, list[str]]) -> int:
    import webbrowser

    pkg_docs = Path(__file__).resolve().parent / "docs" / "index.html"
    repo_docs = Path(__file__).resolve().parents[2] / "docs" / "index.html"
    html_path = pkg_docs if pkg_docs.exists() else repo_docs
    pdf_path = html_path.parent / "AgentFrontier_Quick_Developer_Guide.pdf"
    browser_url = html_path.resolve().as_uri()
    pdf_url = pdf_path.resolve().as_uri() if pdf_path.exists() else ""
    if "open" in opts:
        target = pdf_url if ("pdf" in opts and pdf_url) else browser_url
        webbrowser.open(target)
    _print({
        "html_docs": str(html_path.resolve()),
        "browser_url": browser_url,
        "pdf_guide": str(pdf_path.resolve()) if pdf_path.exists() else "",
        "pdf_url": pdf_url,
    })
    return 0


def _start_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import start_local_mcp

    project_dir = _opt(opts, "dir", "d") or (positional[0] if positional else None)
    res = start_local_mcp(
        project_dir=project_dir,
        connections=opts.get("connection"),
        policy_file=_opt(opts, "policy"),
        host=_opt(opts, "host", default="127.0.0.1") or "127.0.0.1",
        port=int(_opt(opts, "port", default="8000") or "8000"),
        auth_mode=_opt(opts, "auth", default="none") or "none",
        api_key=_opt(opts, "api-key"),
        state_dir=_opt(opts, "state-dir"),
        foreground="foreground" in opts,
    )
    _print(res)
    return 0


def _kg_core_cmd(af: AgentFrontier, cmd: str, positional: list[str], opts: dict[str, list[str]]) -> int:
    if cmd == "policies":
        pol_path = _opt(opts, "policy")
        agent_dir = _opt(opts, "dir")
        if not pol_path and agent_dir:
            cand = Path(agent_dir) / "policy.json"
            if cand.exists():
                pol_path = str(cand)
        if pol_path:
            from .governance.policy import load_document

            doc = load_document(pol_path)
            _print({"policy_file": pol_path, "rules": doc.get("rules", doc) if isinstance(doc, dict) else doc})
            return 0
        if not positional:
            raise _Usage("policies requires --policy <file>, --dir <agent_dir>, or <connection_or_config.json>")

    if not positional:
        raise _Usage(f"{cmd} requires <connection.json> or <agent_dir>")
    target = positional[0]
    tpath = Path(target)
    cfg_file = (tpath / "config.json") if tpath.is_dir() else tpath
    import json as _json
    raw = _json.loads(cfg_file.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "data_sources" in raw:
        conns = [ConnectionConfig.from_json(c) for c in raw["data_sources"]]
    else:
        conns = [ConnectionConfig.from_json(raw)]
    src_id = _opt(opts, "source")
    conn = next((c for c in conns if not src_id or c.id == src_id), conns[0])
    kg = af.knowledge_graph(conn, build=True)
    ds = _opt(opts, "dataset") or ""
    if cmd == "kg-build":
        kg.build(force="force" in opts)
        _print({"source": conn.id, "datasets": len(kg.schema_catalog), "records": len(kg.records), "classifications": len(kg.classification_results)})
    elif cmd == "lineage":
        _print(kg.get_lineage_graph(dataset=ds) if "graph" in opts else kg.get_lineage(dataset=ds))
    elif cmd == "classify":
        _print(kg.get_classifications(dataset=ds))
    elif cmd == "labels":
        _print(kg.get_labels(dataset=ds))
    elif cmd == "policies":
        _print(kg.get_policies())
    elif cmd == "transform":
        fmt = _opt(opts, "format") or "openlineage"
        _print(kg.transform(fmt, dataset=ds))
    return 0


def _stop_cmd(opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import stop_local_mcp

    _print(stop_local_mcp(state_dir=_opt(opts, "state-dir")))
    return 0


def _status_cmd(opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import status_local_mcp

    _print(status_local_mcp(state_dir=_opt(opts, "state-dir")))
    return 0


def _deploy_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.templates import deploy_from_spec

    project_dir = _opt(opts, "dir", "d") or _need(positional, 0, "agent project directory")
    dep = deploy_from_spec(
        project_dir,
        platform=_opt(opts, "platform"),
        environment=_opt(opts, "env", default="dev") or "dev",
        endpoint=_opt(opts, "endpoint"),
        api_key=_opt(opts, "api-key"),
        mcp_url=_opt(opts, "mcp-url"),
        mcp_connection_id=_opt(opts, "mcp-connection-id"),
        keyvault_url=_opt(opts, "keyvault-url"),
        azure_resource_group=_opt(opts, "resource-group"),
        acr_name=_opt(opts, "acr-name"),
        containerapp_env=_opt(opts, "containerapp-env"),
        containerapp_env_rg=_opt(opts, "containerapp-env-rg"),
        auto_mcp="no-auto-mcp" not in opts,
        dry_run="dry-run" in opts,
    )
    out = dep.to_dict()
    out["portal_url"] = dep.metadata.get("portal_url", "")
    _print(out)
    return 0


def _uninstall_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.templates import uninstall_agent_project

    project_dir = _opt(opts, "dir", "d") or _need(positional, 0, "agent project directory")
    res = uninstall_agent_project(
        project_dir,
        endpoint=_opt(opts, "endpoint"),
        api_key=_opt(opts, "api-key"),
        resource_group=_opt(opts, "resource-group"),
        container_app_name=_opt(opts, "containerapp-name"),
        delete_local="delete-local" in opts,
        dry_run="dry-run" in opts,
    )
    _print(res)
    return 0


def _docs_cmd(opts: dict[str, list[str]]) -> int:
    import webbrowser

    pkg_docs = Path(__file__).resolve().parent / "docs" / "index.html"
    repo_docs = Path(__file__).resolve().parents[2] / "docs" / "index.html"
    html_path = pkg_docs if pkg_docs.exists() else repo_docs
    pdf_path = html_path.parent / "AgentFrontier_Quick_Developer_Guide.pdf"
    browser_url = html_path.resolve().as_uri()
    pdf_url = pdf_path.resolve().as_uri() if pdf_path.exists() else ""
    if "open" in opts:
        target = pdf_url if ("pdf" in opts and pdf_url) else browser_url
        webbrowser.open(target)
    _print({
        "html_docs": str(html_path.resolve()),
        "browser_url": browser_url,
        "pdf_guide": str(pdf_path.resolve()) if pdf_path.exists() else "",
        "pdf_url": pdf_url,
    })
    return 0


def _start_cmd(positional: list[str], opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import start_local_mcp

    project_dir = _opt(opts, "dir", "d") or (positional[0] if positional else None)
    res = start_local_mcp(
        project_dir=project_dir,
        connections=opts.get("connection"),
        policy_file=_opt(opts, "policy"),
        host=_opt(opts, "host", default="127.0.0.1") or "127.0.0.1",
        port=int(_opt(opts, "port", default="8000") or "8000"),
        auth_mode=_opt(opts, "auth", default="none") or "none",
        api_key=_opt(opts, "api-key"),
        state_dir=_opt(opts, "state-dir"),
        foreground="foreground" in opts,
    )
    _print(res)
    return 0


def _kg_core_cmd(af: AgentFrontier, cmd: str, positional: list[str], opts: dict[str, list[str]]) -> int:
    if cmd == "policies":
        pol_path = _opt(opts, "policy")
        agent_dir = _opt(opts, "dir")
        if not pol_path and agent_dir:
            cand = Path(agent_dir) / "policy.json"
            if cand.exists():
                pol_path = str(cand)
        if pol_path:
            from .governance.policy import load_document

            doc = load_document(pol_path)
            _print({"policy_file": pol_path, "rules": doc.get("rules", doc) if isinstance(doc, dict) else doc})
            return 0
        if not positional:
            raise _Usage("policies requires --policy <file>, --dir <agent_dir>, or <connection_or_config.json>")

    if not positional:
        raise _Usage(f"{cmd} requires <connection.json> or <agent_dir>")
    target = positional[0]
    tpath = Path(target)
    cfg_file = (tpath / "config.json") if tpath.is_dir() else tpath
    import json as _json
    raw = _json.loads(cfg_file.read_text(encoding="utf-8"))
    if isinstance(raw, dict) and "data_sources" in raw:
        conns = [ConnectionConfig.from_json(c) for c in raw["data_sources"]]
    else:
        conns = [ConnectionConfig.from_json(raw)]
    src_id = _opt(opts, "source")
    conn = next((c for c in conns if not src_id or c.id == src_id), conns[0])
    kg = af.knowledge_graph(conn, build=True)
    ds = _opt(opts, "dataset") or ""
    if cmd == "kg-build":
        kg.build(force="force" in opts)
        _print({"source": conn.id, "datasets": len(kg.schema_catalog), "records": len(kg.records), "classifications": len(kg.classification_results)})
    elif cmd == "lineage":
        _print(kg.get_lineage_graph(dataset=ds) if "graph" in opts else kg.get_lineage(dataset=ds))
    elif cmd == "classify":
        _print(kg.get_classifications(dataset=ds))
    elif cmd == "labels":
        _print(kg.get_labels(dataset=ds))
    elif cmd == "policies":
        _print(kg.get_policies())
    elif cmd == "transform":
        fmt = _opt(opts, "format") or "openlineage"
        _print(kg.transform(fmt, dataset=ds))
    return 0


def _stop_cmd(opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import stop_local_mcp

    _print(stop_local_mcp(state_dir=_opt(opts, "state-dir")))
    return 0


def _status_cmd(opts: dict[str, list[str]]) -> int:
    from .agents.local_mcp import status_local_mcp

    _print(status_local_mcp(state_dir=_opt(opts, "state-dir")))
    return 0


def _split_shell_line(line: str) -> list[str]:
    tokens = shlex.split(line, posix=False)
    cleaned: list[str] = []
    for tok in tokens:
        if len(tok) >= 2 and ((tok[0] == '"' and tok[-1] == '"') or (tok[0] == "'" and tok[-1] == "'")):
            cleaned.append(tok[1:-1])
        else:
            cleaned.append(tok)
    return cleaned


def _interactive_shell() -> int:
    sys.stdout.write(
        "AgentFrontier Interactive Prompt\n"
        "Run commands directly (e.g. 'create agent ...', 'add datasource ...', 'add task ...', "
        "'add governance ...', 'create sample-db ...', 'deploy ...', 'help', 'exit').\n"
    )
    sys.stdout.flush()
    while True:
        try:
            sys.stdout.write("agentfrontier> ")
            sys.stdout.flush()
            line = sys.stdin.readline()
            if line == "":
                sys.stdout.write("\n")
                return 0
            line = line.strip()
        except (EOFError, KeyboardInterrupt):
            sys.stdout.write("\n")
            return 0
        if not line:
            continue
        if line.lower() in ("exit", "quit", "q"):
            return 0
        if line.lower() in ("help", "?"):
            sys.stdout.write(USAGE)
            sys.stdout.flush()
            continue
        try:
            tokens = _split_shell_line(line)
        except ValueError as exc:
            _err(f"parse error: {exc}")
            continue
        if tokens and tokens[0].lower() == "agentfrontier":
            tokens = tokens[1:]
        if not tokens:
            continue
        if tokens[0].lower() in ("shell", "prompt"):
            _err("already inside the AgentFrontier interactive prompt")
            continue
        main(tokens)


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
