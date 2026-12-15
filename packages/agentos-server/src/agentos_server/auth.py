"""Hosted JWT identity verification and workspace RBAC authorization."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Annotated, Literal

import jwt
from agentos.models import StrictInput
from pydantic import Field

Role = Literal["viewer", "operator", "admin"]
Action = Literal["read", "write", "approve", "admin"]
RESOURCE_PATTERN = re.compile(r"^[a-z0-9_-]{1,64}$")

ROLE_PERMISSIONS: dict[Role, frozenset[Action]] = {
    "viewer": frozenset({"read"}),
    "operator": frozenset({"read", "write", "approve"}),
    "admin": frozenset({"read", "write", "approve", "admin"}),
}


class AuthError(Exception):
    def __init__(self, status: int, code: str, title: str) -> None:
        super().__init__(title)
        self.status = status
        self.code = code
        self.title = title


@dataclass(frozen=True)
class VerifiedPrincipal:
    workspace_id: str
    actor_id: str
    role: Role


class HostedIdentityConfig(StrictInput):
    issuer: Annotated[str, Field(min_length=1, max_length=256)]
    audience: Annotated[str, Field(min_length=1, max_length=256)]
    algorithm: Literal["HS256", "RS256"] = "HS256"
    secret_env: Annotated[str, Field(pattern=r"^AGENTOS_AUTH_[A-Z0-9_]{1,52}$")]
    allowed_hosts: Annotated[tuple[str, ...], Field(min_length=1, max_length=16)] = (
        "127.0.0.1:8765",
    )


def authorize(principal: VerifiedPrincipal, action: Action) -> bool:
    return action in ROLE_PERMISSIONS[principal.role]


def require_role(principal: VerifiedPrincipal, action: Action) -> None:
    if not authorize(principal, action):
        raise AuthError(403, "forbidden", f"Role {principal.role} cannot perform {action}")


class JwtAuthenticator:
    """Verify signed JWT tokens and extract strict workspace, actor, and role claims."""

    def __init__(self, config: HostedIdentityConfig) -> None:
        self._config = config

    def _verification_key(self) -> str:
        key = os.environ.get(self._config.secret_env)
        if (
            not key
            or (self._config.algorithm == "HS256" and len(key.encode()) < 32)
            or (self._config.algorithm == "RS256" and "PRIVATE KEY" in key)
        ):
            raise AuthError(503, "auth_unconfigured", "Hosted identity key is unavailable")
        return key

    def check_configuration(self) -> None:
        key = self._verification_key()
        try:
            jwt.get_algorithm_by_name(self._config.algorithm).prepare_key(key)
        except (jwt.PyJWTError, ValueError, TypeError, KeyError):
            raise AuthError(503, "auth_unconfigured", "Invalid verification key") from None

    def verify(self, token: str) -> VerifiedPrincipal:
        if not token or not token.isascii() or len(token) > 4096:
            raise AuthError(401, "unauthenticated", "A valid bearer token is required")
        key = self._verification_key()
        try:
            claims = jwt.decode(
                token,
                key,
                algorithms=[self._config.algorithm],
                audience=self._config.audience,
                issuer=self._config.issuer,
                options={
                    "require": ["exp", "iss", "aud", "sub", "workspace_id", "role"],
                    "verify_signature": True,
                    "verify_exp": True,
                    "verify_iss": True,
                    "verify_aud": True,
                },
            )
        except (jwt.PyJWTError, TypeError, ValueError, OverflowError):
            raise AuthError(401, "unauthenticated", "A valid bearer token is required") from None

        workspace_id = claims.get("workspace_id")
        actor_id = claims.get("sub")
        role = claims.get("role")
        if (
            not isinstance(workspace_id, str)
            or not isinstance(actor_id, str)
            or not RESOURCE_PATTERN.fullmatch(workspace_id)
            or not RESOURCE_PATTERN.fullmatch(actor_id)
            or not isinstance(role, str)
            or role not in ROLE_PERMISSIONS
        ):
            raise AuthError(401, "invalid_claims", "Token claims failed workspace validation")
        return VerifiedPrincipal(workspace_id=workspace_id, actor_id=actor_id, role=role)
