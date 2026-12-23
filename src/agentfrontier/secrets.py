"""Secret references of the form ``${scheme:reference}`` in connection properties and auth values.

Built in: ``env`` (environment variable) and ``file`` (file content, trailing newline removed). Register more (a
vault, a cloud secret manager) with ``AgentFrontier(secret_resolvers=[...])``. Error messages name the reference,
never a value.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping

from . import json_util as J
from .errors import AgentFrontierError

_REF = re.compile(r"\$\{([a-zA-Z][a-zA-Z0-9_-]*):([^}]+)}")


class SecretResolver:
    """Resolves one scheme. Subclass it, or use ``SecretResolver("vault", lambda ref: ...)``."""

    def __init__(self, scheme: str | None = None, fn: Callable[[str], str] | None = None):
        if scheme is not None:
            self.scheme = scheme
        self._fn = fn

    scheme: str = ""

    def resolve(self, reference: str) -> str:
        """The secret value; raise ``AgentFrontierError`` with code INVALID_CONFIG when it does not exist."""
        if self._fn is None:
            raise NotImplementedError
        return self._fn(reference)


class Secrets:
    def __init__(self, extra: Iterable[SecretResolver] = (), env: Callable[[str], str | None] | None = None):
        env_fn = env if env is not None else os.environ.get

        def from_env(reference: str) -> str:
            v = env_fn(reference)
            if v is None:
                raise AgentFrontierError.invalid_config("environment variable " + reference + " is not set")
            return v

        def from_file(reference: str) -> str:
            try:
                s = Path(J.jtrim(reference)).read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                raise AgentFrontierError.invalid_config("cannot read secret file " + reference) from None
            return J.strip_trailing(s) if s.endswith("\n") else s

        self._resolvers: dict[str, SecretResolver] = {"env": SecretResolver("env", from_env),
                                                      "file": SecretResolver("file", from_file)}
        for r in extra:
            self._resolvers[r.scheme] = r

    def resolve(self, value: str | None) -> str | None:
        if value is None or "${" not in value:
            return value

        def sub(m: re.Match) -> str:
            r = self._resolvers.get(m.group(1))
            if r is None:
                return m.group()  # not a secret reference we know (it may be literal text); leave it alone
            return r.resolve(J.jtrim(m.group(2)))

        return _REF.sub(sub, value)

    def resolve_all(self, values: Mapping[str, str]) -> dict[str, str]:
        return {k: self.resolve(v) for k, v in values.items()}

    def resolve_deep(self, v: Any) -> Any:
        if isinstance(v, str):
            return self.resolve(v)
        if isinstance(v, dict):
            return {k: self.resolve_deep(x) for k, x in v.items()}
        if isinstance(v, list):
            return [self.resolve_deep(x) for x in v]
        return v


class AzureKeyVaultSecretResolver(SecretResolver):
    """Resolves ``${akv:<secret-name>}`` from Azure Key Vault using Managed Identity (IMDS / ACA) or local CLI."""

    scheme = "akv"

    def __init__(
        self,
        vault_url: str,
        *,
        use_managed_identity: bool = True,
        client_id: str | None = None,
        allow_cli_fallback: bool = True,
        scheme: str = "akv",
    ):
        super().__init__(scheme=scheme)
        self.vault_url = vault_url.rstrip("/")
        self.use_managed_identity = use_managed_identity
        self.client_id = client_id
        self.allow_cli_fallback = allow_cli_fallback
        self._cache: dict[str, str] = {}

    def _get_managed_identity_token(self) -> str:
        resource = "https://vault.azure.net"
        identity_ep = os.environ.get("IDENTITY_ENDPOINT")
        identity_hdr = os.environ.get("IDENTITY_HEADER")
        if identity_ep and identity_hdr:
            qs = urllib.parse.urlencode(
                {"api-version": "2019-08-01", "resource": resource, **({"client_id": self.client_id} if self.client_id else {})}
            )
            req = urllib.request.Request(f"{identity_ep}?{qs}", headers={"X-IDENTITY-HEADER": identity_hdr})
        else:
            qs = urllib.parse.urlencode(
                {"api-version": "2018-02-01", "resource": resource, **({"client_id": self.client_id} if self.client_id else {})}
            )
            req = urllib.request.Request(
                f"http://169.254.169.254/metadata/identity/oauth2/token?{qs}",
                headers={"Metadata": "true"},
            )
        with urllib.request.urlopen(req, timeout=5) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        token = data.get("access_token")
        if not token:
            raise AgentFrontierError.invalid_config(f"Managed Identity token missing for Key Vault {self.vault_url}")
        return str(token)

    def _get_cli_token(self) -> str:
        import shutil
        import subprocess

        az = shutil.which("az") or shutil.which("az.cmd") or shutil.which("az.CMD")
        if not az and os.name == "nt":
            for cand in (
                r"C:\Program Files\Microsoft SDKs\Azure\CLI2\wbin\az.cmd",
                r"C:\Program Files (x86)\Microsoft SDKs\Azure\CLI2\wbin\az.cmd",
            ):
                if os.path.exists(cand):
                    az = cand
                    break
        if not az:
            az = "az.cmd" if os.name == "nt" else "az"
        out = subprocess.check_output(
            [az, "account", "get-access-token", "--resource", "https://vault.azure.net", "--query", "accessToken", "-o", "tsv"],
            text=True,
            timeout=15,
        ).strip()
        if not out:
            raise AgentFrontierError.invalid_config("az CLI returned empty Key Vault token")
        return out

    def _resolve_gcp_secret(self, name: str) -> str:
        # Format: projects/<project>/secrets/<secret>/versions/<version> or projects/<project>/secrets/<secret>
        import base64

        parts = [p for p in self.vault_url.strip("/").split("/") if p]
        project = parts[1] if len(parts) >= 2 and parts[0] == "projects" else ""
        secret = parts[3] if len(parts) >= 4 and parts[2] == "secrets" else name
        version = parts[5] if len(parts) >= 6 and parts[4] == "versions" else "latest"

        # 1) Cloud Run / GCE Metadata Server + Secret Manager REST API (no gcloud CLI needed)
        if project:
            try:
                tok_req = urllib.request.Request(
                    "http://metadata.google.internal/computeMetadata/v1/instance/service-accounts/default/token",
                    headers={"Metadata-Flavor": "Google"},
                )
                with urllib.request.urlopen(tok_req, timeout=3) as resp:
                    token = json.loads(resp.read().decode("utf-8")).get("access_token", "")
                if token:
                    sm_url = f"https://secretmanager.googleapis.com/v1/projects/{project}/secrets/{urllib.parse.quote(secret)}/versions/{version}:access"
                    sm_req = urllib.request.Request(sm_url, headers={"Authorization": f"Bearer {token}"})
                    with urllib.request.urlopen(sm_req, timeout=10) as sm_resp:
                        sm_data = json.loads(sm_resp.read().decode("utf-8"))
                    b64_payload = (sm_data.get("payload") or {}).get("data") or ""
                    if b64_payload:
                        val = base64.b64decode(b64_payload).decode("utf-8")
                        self._cache[name] = val
                        return val
            except Exception:
                pass

        # 2) Local developer fallback via gcloud CLI
        gcloud_bin = shutil.which("gcloud")
        if not gcloud_bin and os.name == "nt":
            win_gc = Path.home() / "AppData" / "Local" / "Google" / "Cloud SDK" / "google-cloud-sdk" / "bin" / "gcloud.CMD"
            if win_gc.exists():
                gcloud_bin = str(win_gc)
        gcloud_bin = gcloud_bin or "gcloud"
        cmd = [gcloud_bin, "secrets", "versions", "access", version, f"--secret={secret}"]
        if project:
            cmd.append(f"--project={project}")
        try:
            val = subprocess.check_output(cmd, text=True, timeout=15).strip()
        except Exception as e:
            raise AgentFrontierError.invalid_config(f"failed to resolve GCP Secret Manager secret '{secret}': {e}") from None
        if not val:
            raise AgentFrontierError.invalid_config(f"GCP Secret Manager secret '{secret}' returned empty value")
        self._cache[name] = val
        return val

    def _resolve_aws_secret(self, name: str) -> str:
        aws_bin = shutil.which("aws") or "aws"
        cmd = [aws_bin, "secretsmanager", "get-secret-value", "--secret-id", self.vault_url, "--query", "SecretString", "--output", "text"]
        try:
            val = subprocess.check_output(cmd, text=True, timeout=15).strip()
        except Exception as e:
            raise AgentFrontierError.invalid_config(f"failed to resolve AWS Secrets Manager secret '{name}': {e}") from None
        if not val:
            raise AgentFrontierError.invalid_config(f"AWS Secrets Manager secret '{name}' returned empty value")
        self._cache[name] = val
        return val

    def resolve(self, reference: str) -> str:
        name = J.jtrim(reference)
        if name in self._cache:
            return self._cache[name]
        env_override = os.environ.get(f"AKV_SECRET_{name.upper().replace('-', '_')}")
        if env_override:
            self._cache[name] = env_override
            return env_override

        if self.vault_url.startswith("projects/"):
            return self._resolve_gcp_secret(name)
        if self.vault_url.startswith("arn:aws:secretsmanager:"):
            return self._resolve_aws_secret(name)

        token: str | None = None
        if self.use_managed_identity:
            try:
                token = self._get_managed_identity_token()
            except Exception:
                token = None
        if token is None and self.allow_cli_fallback:
            try:
                token = self._get_cli_token()
            except Exception:
                token = None
        if not token:
            raise AgentFrontierError.invalid_config(f"cannot acquire token to resolve akv secret '{name}'")

        url = f"{self.vault_url}/secrets/{urllib.parse.quote(name)}?api-version=7.4"
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            val = data.get("value")
            if val is None:
                raise AgentFrontierError.invalid_config(f"secret '{name}' has no value in Key Vault")
            self._cache[name] = str(val)
            return self._cache[name]
        except urllib.error.HTTPError as e:
            raise AgentFrontierError.invalid_config(f"Key Vault secret '{name}' HTTP {e.code}") from None
        except AgentFrontierError:
            raise
        except Exception:
            raise AgentFrontierError.invalid_config(f"failed to resolve Key Vault secret '{name}'") from None
