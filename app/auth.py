"""Role-based access control (RBAC) for loan_officer, manager, and auditor."""

from __future__ import annotations

from typing import Callable

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.config import AUTH_TOKENS, Actor

bearer_scheme = HTTPBearer(
    auto_error=False,
    scheme_name="BearerAuth",
    description=(
        "Role-based Bearer tokens: officer-token-01 (loan_officer), "
        "manager-token-01 (manager), auditor-token-01 (auditor)."
    ),
)


def get_current_actor(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
) -> Actor:
    """Validate Bearer token and return the authenticated Actor."""
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing or malformed Authorization Bearer token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    token = credentials.credentials.strip()
    actor = AUTH_TOKENS.get(token)
    if actor is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid API token",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return actor


def require_roles(*allowed_roles: str) -> Callable[[Actor], Actor]:
    """Dependency factory enforcing that the caller holds one of `allowed_roles`."""

    def _dependency(actor: Actor = Depends(get_current_actor)) -> Actor:
        if actor.role not in allowed_roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=f"Role '{actor.role}' is not permitted for this operation. Required: {list(allowed_roles)}",
            )
        return actor

    return _dependency
