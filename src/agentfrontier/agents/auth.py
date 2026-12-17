"""Authentication & Agent Identity validation for AgentFrontier MCP connections.

Supports:
  - ``unauthenticated``: unsecure local/dev mode (rejected in ``prod`` environments).
  - ``entra_id``: Microsoft Entra ID JWT Bearer validation for Agent Identity (Managed Identity /
    Service Principal ``azp``/``appid``) with optional failover to User Identity (``oid``/``sub``/``upn``).
  - ``api_key``: static/vault-resolved API key via ``x-api-key`` or ``Authorization: Bearer``.
  - ``multi``: accepts either Entra ID Bearer token or configured API key.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from ..errors import AUTH_FAILED, INVALID_CONFIG, POLICY_DENIED, AgentFrontierError


class MCPAuthMode:
    UNAUTHENTICATED = "unauthenticated"
    ENTRA_ID = "entra_id"
    API_KEY = "api_key"
    MULTI = "multi"


@dataclass
class AuthenticatedIdentity:
    identity_type: str  # "agent" | "user" | "api_key" | "unauthenticated"
    subject: str
    name: str = ""
    tenant_id: str | None = None
    app_id: str | None = None
    roles: list[str] = field(default_factory=list)
    claims: dict[str, Any] = field(default_factory=dict)

    def to_diagnostics(self) -> dict[str, Any]:
        return {
            "identity_type": self.identity_type,
            "subject": self.subject,
            "name": self.name or self.subject,
            "tenant_id": self.tenant_id,
            "app_id": self.app_id,
            "roles": self.roles,
        }


@dataclass
class MCPAuthConfig:
    """Authentication configuration for an AgentFrontier MCP server or deployment."""

    mode: str = MCPAuthMode.UNAUTHENTICATED
    environment: str = "dev"
    tenant_id: str | None = None
    audience: str | None = None
    allowed_agent_ids: list[str] = field(default_factory=list)
    allowed_user_ids: list[str] = field(default_factory=list)
    allow_user_fallback: bool = True
    api_keys: list[str] = field(default_factory=list)
    verify_signature: bool = True
    allow_unauthenticated_in_prod: bool = False

    def validate_for_environment(self) -> None:
        m = (self.mode or MCPAuthMode.UNAUTHENTICATED).lower()
        if m not in (MCPAuthMode.UNAUTHENTICATED, MCPAuthMode.ENTRA_ID, MCPAuthMode.API_KEY, MCPAuthMode.MULTI):
            raise AgentFrontierError(INVALID_CONFIG, f"Unsupported MCP auth mode: {self.mode!r}")
        if (self.environment or "dev").lower() == "prod" and m == MCPAuthMode.UNAUTHENTICATED and not self.allow_unauthenticated_in_prod:
            raise AgentFrontierError(
                POLICY_DENIED,
                "Production deployments require an authenticated MCP flow (entra_id, api_key, or multi). "
                "Unauthenticated MCP connections are blocked in prod.",
            )


def _decode_jwt_unverified(token: str) -> dict[str, Any]:
    parts = token.split(".")
    if len(parts) != 3:
        raise AgentFrontierError(AUTH_FAILED, "Malformed JWT Bearer token")
    payload_b64 = parts[1] + "=" * (-len(parts[1]) % 4)
    try:
        return json.loads(base64.urlsafe_b64decode(payload_b64.encode("ascii")).decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise AgentFrontierError(AUTH_FAILED, f"Cannot decode JWT payload: {exc}") from exc


class MCPAuthenticator:
    """Validates incoming MCP HTTP headers against :class:`MCPAuthConfig`."""

    def __init__(
        self,
        config: MCPAuthConfig,
        token_decoder: Callable[[str, MCPAuthConfig], dict[str, Any]] | None = None,
    ):
        self.config = config
        self.config.validate_for_environment()
        self._token_decoder = token_decoder
        self._jwks_clients: dict[str, Any] = {}

    def authenticate(self, headers: Mapping[str, str]) -> AuthenticatedIdentity:
        norm = {k.lower(): v for k, v in headers.items()}
        mode = (self.config.mode or MCPAuthMode.UNAUTHENTICATED).lower()

        if mode == MCPAuthMode.UNAUTHENTICATED:
            return AuthenticatedIdentity(identity_type="unauthenticated", subject="anonymous", name="anonymous")

        api_key = (norm.get("x-api-key") or "").strip()
        auth_hdr = (norm.get("authorization") or "").strip()
        bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""

        if mode == MCPAuthMode.API_KEY:
            candidate = api_key or bearer
            return self._check_api_key(candidate)

        if mode == MCPAuthMode.ENTRA_ID:
            if not bearer:
                raise AgentFrontierError(AUTH_FAILED, "Missing Authorization: Bearer <Entra ID token>")
            return self._check_entra_jwt(bearer)

        # multi: try Entra ID JWT first (if bearer looks like a JWT), else API key
        if bearer and bearer.count(".") == 2:
            try:
                return self._check_entra_jwt(bearer)
            except AgentFrontierError:
                if api_key or self.config.api_keys:
                    pass
                else:
                    raise
        candidate = api_key or bearer
        if candidate and self.config.api_keys:
            return self._check_api_key(candidate)
        raise AgentFrontierError(AUTH_FAILED, "Authentication failed: provide valid Entra ID Bearer token or API key")

    def _check_api_key(self, candidate: str) -> AuthenticatedIdentity:
        if not candidate or candidate not in self.config.api_keys:
            raise AgentFrontierError(AUTH_FAILED, "Invalid or missing MCP API key")
        return AuthenticatedIdentity(identity_type="api_key", subject="api_key_client", name="api-key-client")

    def _check_entra_jwt(self, token: str) -> AuthenticatedIdentity:
        if self._token_decoder is not None:
            claims = self._token_decoder(token, self.config)
        elif self.config.verify_signature:
            claims = self._verify_with_jwks(token)
        else:
            claims = _decode_jwt_unverified(token)

        now = time.time()
        exp = claims.get("exp")
        if exp is not None and float(exp) < now:
            raise AgentFrontierError(AUTH_FAILED, "Entra ID token has expired")
        nbf = claims.get("nbf")
        if nbf is not None and float(nbf) > now + 60:
            raise AgentFrontierError(AUTH_FAILED, "Entra ID token is not yet valid")

        if self.config.tenant_id:
            tid = claims.get("tid")
            if tid and tid != self.config.tenant_id:
                raise AgentFrontierError(AUTH_FAILED, f"Token tenant {tid!r} does not match expected tenant")

        if self.config.audience:
            aud = claims.get("aud")
            if isinstance(aud, list):
                ok_aud = self.config.audience in aud
            else:
                ok_aud = aud == self.config.audience
            if not ok_aud:
                raise AgentFrontierError(AUTH_FAILED, f"Token audience {aud!r} does not match {self.config.audience!r}")

        # 1. Prefer Agent Identity (Managed Identity / App / Service Principal)
        app_id = claims.get("azp") or claims.get("appid")
        idtyp = str(claims.get("idtyp") or "").lower()
        oid = claims.get("oid") or claims.get("sub")
        is_agent_token = idtyp == "app" or (bool(app_id) and not claims.get("preferred_username") and not claims.get("upn"))

        if is_agent_token:
            agent_subject = str(oid or app_id or "unknown-agent")
            if self.config.allowed_agent_ids:
                if agent_subject not in self.config.allowed_agent_ids and str(app_id) not in self.config.allowed_agent_ids:
                    raise AgentFrontierError(AUTH_FAILED, f"Agent identity {agent_subject!r} is not authorized")
            return AuthenticatedIdentity(
                identity_type="agent",
                subject=agent_subject,
                name=str(claims.get("app_displayname") or app_id or agent_subject),
                tenant_id=claims.get("tid"),
                app_id=str(app_id) if app_id else None,
                roles=list(claims.get("roles") or []),
                claims=claims,
            )

        # 2. Failover to User Identity when agent identity is absent
        if not self.config.allow_user_fallback:
            raise AgentFrontierError(AUTH_FAILED, "Agent identity required and user fallback is disabled")

        user_subject = str(oid or claims.get("sub") or claims.get("upn") or claims.get("preferred_username") or "")
        if not user_subject:
            raise AgentFrontierError(AUTH_FAILED, "Entra ID token contains neither agent nor user identity")
        if self.config.allowed_user_ids:
            upn = str(claims.get("preferred_username") or claims.get("upn") or "")
            if user_subject not in self.config.allowed_user_ids and upn not in self.config.allowed_user_ids:
                raise AgentFrontierError(AUTH_FAILED, f"User identity {user_subject!r} is not authorized")

        return AuthenticatedIdentity(
            identity_type="user",
            subject=user_subject,
            name=str(claims.get("name") or claims.get("preferred_username") or claims.get("upn") or user_subject),
            tenant_id=claims.get("tid"),
            app_id=str(app_id) if app_id else None,
            roles=list(claims.get("roles") or []),
            claims=claims,
        )

    def _verify_with_jwks(self, token: str) -> dict[str, Any]:
        try:
            import jwt  # type: ignore[import-not-found]
        except ImportError as exc:
            raise AgentFrontierError(
                INVALID_CONFIG,
                "PyJWT is required for Entra ID signature verification (or set verify_signature=False for local testing)",
            ) from exc

        unverified = _decode_jwt_unverified(token)
        tid = self.config.tenant_id or unverified.get("tid") or "common"
        jwks_url = f"https://login.microsoftonline.com/{tid}/discovery/v2.0/keys"
        client = self._jwks_clients.get(jwks_url)
        if client is None:
            client = jwt.PyJWKClient(jwks_url)
            self._jwks_clients[jwks_url] = client
        try:
            signing_key = client.get_signing_key_from_jwt(token)
            options = {"verify_aud": bool(self.config.audience)}
            return jwt.decode(
                token,
                signing_key.key,
                algorithms=["RS256"],
                audience=self.config.audience,
                options=options,
            )
        except Exception as exc:  # noqa: BLE001
            raise AgentFrontierError(AUTH_FAILED, f"Entra ID JWT signature verification failed: {exc}") from exc
