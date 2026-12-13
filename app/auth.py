"""Simple stand-in for a real login system.

We trust two headers that say who the user is and what role they have. In production, a gateway
would check the login and set these headers. It must also remove any copies sent by the caller, and
nobody should be able to reach this service without going through the gateway.
"""

from dataclasses import dataclass
from enum import StrEnum
from typing import Annotated

from fastapi import Depends, Header, HTTPException


class Role(StrEnum):
    PLANNER = "planner"
    VIEWER = "viewer"


@dataclass(frozen=True)
class User:
    id: str
    role: Role


def current_user(
    x_user_id: Annotated[str | None, Header()] = None,
    x_user_role: Annotated[str | None, Header()] = None,
) -> User:
    if not x_user_id or x_user_role not in set(Role):
        raise HTTPException(401, "Missing or invalid X-User-Id / X-User-Role headers")
    return User(id=x_user_id, role=Role(x_user_role))


def require_planner(user: Annotated[User, Depends(current_user)]) -> User:
    if user.role is not Role.PLANNER:
        raise HTTPException(403, "Only planners can do this")
    return user


CurrentUser = Annotated[User, Depends(current_user)]
Planner = Annotated[User, Depends(require_planner)]
