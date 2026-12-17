"""Local AgentFrontier MCP Server process manager (start / stop / status) for Claude & AI tools."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
import urllib.request
from pathlib import Path
from typing import Any


def _state_file(state_dir: str | Path | None = None) -> Path:
    base = Path(state_dir) if state_dir else (Path.home() / ".agentfrontier")
    base.mkdir(parents=True, exist_ok=True)
    return base / "local_mcp.json"


def _is_pid_running(pid: int) -> bool:
    if pid <= 0:
        return False
    if os.name == "nt":
        proc = subprocess.run(
            ["tasklist", "/FI", f"PID eq {pid}", "/NH"],
            capture_output=True, text=True, check=False,
        )
        return str(pid) in (proc.stdout or "")
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def claude_mcp_snippet(mcp_url: str, *, server_name: str = "agentfrontier") -> dict[str, Any]:
    return {
        "mcpServers": {
            server_name: {
                "url": mcp_url,
                "transport": "streamable-http",
            }
        }
    }


def start_local_mcp(
    *,
    project_dir: str | Path | None = None,
    connections: list[str | Path] | None = None,
    policy_file: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    auth_mode: str = "none",
    api_key: str | None = None,
    state_dir: str | Path | None = None,
    foreground: bool = False,
) -> dict[str, Any]:
    """Start a local AgentFrontier MCP server endpoint for Claude Desktop / Cursor / AI tools."""
    sf = _state_file(state_dir)
    if sf.exists():
        existing = json.loads(sf.read_text(encoding="utf-8"))
        old_pid = int(existing.get("pid", 0) or 0)
        if _is_pid_running(old_pid):
            return {
                "started": True,
                "already_running": True,
                **existing,
                "claude_desktop_config": claude_mcp_snippet(existing["mcp_url"]),
            }

    if foreground:
        return _serve_foreground(
            project_dir=project_dir,
            connections=connections,
            policy_file=policy_file,
            host=host,
            port=port,
            auth_mode=auth_mode,
            api_key=api_key,
        )

    cmd = [
        sys.executable, "-m", "agentfrontier.agents.local_mcp",
        "--host", host,
        "--port", str(port),
        "--auth", auth_mode,
    ]
    if project_dir:
        cmd.extend(["--dir", str(Path(project_dir).resolve())])
    for c in (connections or []):
        cmd.extend(["--connection", str(Path(c).resolve())])
    if policy_file:
        cmd.extend(["--policy", str(Path(policy_file).resolve())])
    if api_key:
        cmd.extend(["--api-key", api_key])

    log_path = sf.parent / "local_mcp.log"
    log_fp = open(log_path, "ab")
    popen_kwargs: dict[str, Any] = {
        "stdout": log_fp,
        "stderr": subprocess.STDOUT,
        "stdin": subprocess.DEVNULL,
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    mcp_url = f"http://{host}:{port}/mcp"
    health_url = f"http://{host}:{port}/health"

    # Wait briefly for /health to respond
    healthy = False
    for _ in range(25):
        if proc.poll() is not None:
            break
        try:
            with urllib.request.urlopen(health_url, timeout=1) as resp:
                if resp.status == 200:
                    healthy = True
                    break
        except Exception:
            time.sleep(0.2)

    state = {
        "pid": proc.pid,
        "host": host,
        "port": port,
        "auth_mode": auth_mode,
        "mcp_url": mcp_url,
        "health_url": health_url,
        "project_dir": str(Path(project_dir).resolve()) if project_dir else "",
        "log_file": str(log_path),
        "healthy": healthy,
    }
    sf.write_text(json.dumps(state, indent=2), encoding="utf-8")
    return {
        "started": True,
        "already_running": False,
        **state,
        "claude_desktop_config": claude_mcp_snippet(mcp_url),
    }


def stop_local_mcp(*, state_dir: str | Path | None = None) -> dict[str, Any]:
    """Stop the running local AgentFrontier MCP server."""
    sf = _state_file(state_dir)
    if not sf.exists():
        return {"stopped": False, "reason": "not_running"}
    state = json.loads(sf.read_text(encoding="utf-8"))
    pid = int(state.get("pid", 0) or 0)
    stopped = False
    if pid > 0 and _is_pid_running(pid):
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
            stopped = True
        else:
            try:
                os.kill(pid, signal.SIGTERM)
                stopped = True
            except OSError:
                stopped = False
    sf.unlink(missing_ok=True)
    return {"stopped": stopped, "pid": pid, "mcp_url": state.get("mcp_url", "")}


def status_local_mcp(*, state_dir: str | Path | None = None) -> dict[str, Any]:
    """Check whether the local AgentFrontier MCP server is currently running."""
    sf = _state_file(state_dir)
    if not sf.exists():
        return {"running": False}
    state = json.loads(sf.read_text(encoding="utf-8"))
    pid = int(state.get("pid", 0) or 0)
    running = _is_pid_running(pid)
    return {"running": running, **state, "claude_desktop_config": claude_mcp_snippet(state.get("mcp_url", ""))}


def _serve_foreground(
    *,
    project_dir: str | Path | None = None,
    connections: list[str | Path] | None = None,
    policy_file: str | Path | None = None,
    host: str = "127.0.0.1",
    port: int = 8000,
    auth_mode: str = "none",
    api_key: str | None = None,
) -> dict[str, Any]:
    import uvicorn
    from ..governance import Governance, RuleClassifier, RulePDP
    from ..model import ConnectionConfig
    from ..sdk import AgentFrontier
    from .auth import MCPAuthConfig, MCPAuthMode
    from .mcp_http import create_mcp_fastapi_app
    from .templates import load_agent_spec

    conns: list[ConnectionConfig] = []
    gov = None
    spec_name = "agentfrontier-local-mcp"

    if project_dir:
        path, spec = load_agent_spec(project_dir)
        spec_name = spec.get("name", spec_name)
        for ds in (spec.get("data_sources") or []):
            conns.append(ConnectionConfig.from_json(ds))
        pol_path = Path(policy_file) if policy_file else (path.parent / (spec.get("policy_file") or "policy.json"))
        if pol_path.exists():
            gov = Governance(RulePDP.from_file(pol_path), subject="local-mcp", purpose="assistant", classifier=RuleClassifier.builtin())

    for c_path in (connections or []):
        raw = json.loads(Path(c_path).read_text(encoding="utf-8"))
        conns.append(ConnectionConfig.from_json(raw))

    if gov is None and policy_file and Path(policy_file).exists():
        gov = Governance(RulePDP.from_file(policy_file), subject="local-mcp", purpose="assistant", classifier=RuleClassifier.builtin())

    af = AgentFrontier(governance=gov)
    mode_map = {
        "none": MCPAuthMode.UNAUTHENTICATED,
        "unsecure": MCPAuthMode.UNAUTHENTICATED,
        "unauthenticated": MCPAuthMode.UNAUTHENTICATED,
        "api_key": MCPAuthMode.API_KEY,
        "entra": MCPAuthMode.ENTRA_ID,
        "entra_id": MCPAuthMode.ENTRA_ID,
        "multi": MCPAuthMode.MULTI,
    }
    auth_cfg = MCPAuthConfig(
        mode=mode_map.get(auth_mode.lower(), MCPAuthMode.UNAUTHENTICATED),
        environment="dev",
        api_keys=[api_key] if api_key else [],
    )
    app = create_mcp_fastapi_app(af, conns, auth_config=auth_cfg, server_name=spec_name, governance=gov)
    uvicorn.run(app, host=host, port=port, log_level="warning")
    return {"stopped": True}


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Run local AgentFrontier MCP server")
    p.add_argument("--dir", default=None)
    p.add_argument("--connection", action="append", default=[])
    p.add_argument("--policy", default=None)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--auth", default="none")
    p.add_argument("--api-key", default=None)
    args = p.parse_args()
    _serve_foreground(
        project_dir=args.dir,
        connections=args.connection,
        policy_file=args.policy,
        host=args.host,
        port=args.port,
        auth_mode=args.auth,
        api_key=args.api_key,
    )
