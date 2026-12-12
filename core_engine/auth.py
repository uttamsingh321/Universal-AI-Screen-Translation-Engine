"""RBAC and JWT authentication manager for Module 15."""

from __future__ import annotations

import os
import sys
import time
from functools import wraps
from typing import Any, Callable

import jwt
from flask import g, jsonify, request

VALID_ROLES: tuple[str, ...] = ("Admin", "Reviewer", "AppOwner", "Agent")
_TEST_ONLY_SECRET = "module15-test-only-jwt-secret-key-32-bytes"


def _is_test_or_dev_env() -> bool:
    env = os.environ.get("MODULE15_ENV", "production").strip().lower()
    if env in ("test", "testing", "dev", "development"):
        return True
    return "PYTEST_CURRENT_TEST" in os.environ or "unittest" in sys.modules


class RBACManager:
    """Role-Based Access Control manager backed by PyJWT."""

    def __init__(
        self,
        secret: str | None = None,
        algorithm: str = "HS256",
        token_ttl_seconds: int = 43200,
    ) -> None:
        resolved_secret = secret or os.environ.get("MODULE15_JWT_SECRET")
        if not resolved_secret:
            if _is_test_or_dev_env():
                resolved_secret = _TEST_ONLY_SECRET
            else:
                raise RuntimeError(
                    "MODULE15_JWT_SECRET environment variable must be set in production mode."
                )
        self.secret = resolved_secret
        self.algorithm = algorithm
        self.token_ttl_seconds = token_ttl_seconds

    def issue_token(
        self,
        username: str,
        role: str,
        extra_claims: dict[str, Any] | None = None,
    ) -> str:
        """Issue a signed JWT for the given username and role."""
        if not username or not username.strip():
            raise ValueError("username must be non-empty")
        if role not in VALID_ROLES:
            raise ValueError(f"Invalid role '{role}'. Must be one of {VALID_ROLES}")

        now = int(time.time())
        payload: dict[str, Any] = {
            "sub": username.strip(),
            "role": role,
            "iat": now,
            "exp": now + self.token_ttl_seconds,
        }
        if extra_claims:
            for key, value in extra_claims.items():
                if key not in {"sub", "role", "iat", "exp"}:
                    payload[key] = value

        token = jwt.encode(payload, self.secret, algorithm=self.algorithm)
        if isinstance(token, bytes):
            token = token.decode("utf-8")
        return token

    def verify_token(self, token: str) -> dict[str, Any]:
        """Verify and decode a JWT, returning its claims."""
        if not token:
            raise ValueError("Empty token")
        claims = jwt.decode(token, self.secret, algorithms=[self.algorithm])
        if claims.get("role") not in VALID_ROLES:
            raise jwt.InvalidTokenError("Token contains invalid role")
        return claims

    def extract_bearer_token(self) -> str | None:
        """Extract Bearer token from the current Flask request Authorization header."""
        auth_header = request.headers.get("Authorization", "")
        if auth_header.startswith("Bearer "):
            token = auth_header[len("Bearer ") :].strip()
            return token or None
        return None

    def get_current_actor(self, default_actor: str = "anonymous", default_role: str = "Agent") -> tuple[str, str]:
        """Best-effort extraction of (actor, role) from the current request without failing."""
        token = self.extract_bearer_token()
        if not token:
            return default_actor, default_role
        try:
            claims = self.verify_token(token)
            return str(claims.get("sub", default_actor)), str(claims.get("role", default_role))
        except Exception:
            return default_actor, default_role

    def require_role(self, *roles: str) -> Callable[..., Any]:
        """Flask route decorator enforcing valid JWT and role membership."""
        for role in roles:
            if role not in VALID_ROLES:
                raise ValueError(f"Invalid role in require_role: '{role}'")

        def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
            @wraps(fn)
            def wrapper(*args: Any, **kwargs: Any) -> Any:
                token = self.extract_bearer_token()
                if not token:
                    return jsonify({"error": "Missing or invalid authorization token"}), 401
                try:
                    claims = self.verify_token(token)
                except jwt.ExpiredSignatureError:
                    return jsonify({"error": "Token has expired"}), 401
                except Exception:
                    return jsonify({"error": "Invalid authorization token"}), 401

                user_role = claims.get("role")
                if roles and user_role not in roles:
                    return (
                        jsonify(
                            {
                                "error": "Insufficient permissions",
                                "required_roles": list(roles),
                                "role": user_role,
                            }
                        ),
                        403,
                    )

                g.current_user = claims
                return fn(*args, **kwargs)

            return wrapper

        return decorator
