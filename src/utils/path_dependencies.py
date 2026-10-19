import logging
import re
from typing import Annotated, Literal

from fastapi import Depends, Header, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.access_service.base import KeyCheck
from src.config import Config
from src.constants import ADMIN_ROLE, DISABLED_DETAIL, USER_DISABLED_DETAIL
from src.globals import access_service, agent_dao, auth_service
from src.models.agent import Agent
from src.models.users.user import User


logger = logging.getLogger(__name__)

_agent_not_found = HTTPException(status_code=404, detail="Agent not found.")
_not_authorized = HTTPException(status_code=403, detail="Unauthorized")
_not_authenticated = HTTPException(
    status_code=401,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)
# auto_error=False: a missing or non-Bearer header gives None instead of a
# 401, so routes that also accept a body access key can use it. get_auth
# raises the 401 itself.
_security = HTTPBearer(auto_error=False)
# Three non-empty base64url segments separated by dots: header.payload.signature
_JWT_SHAPE = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")


def get_auth(
    auth_header: Annotated[HTTPAuthorizationCredentials | None, Depends(_security)],
) -> str:
    """Gets the authentication headers. Returns either JWT token if it is one or a access token. Both are string.

    Args:
        auth_header (HTTPAuthorizationCredentials | None): the parsed ``Authorization: Bearer`` header
    Raises:
        HTTPException: 401 if there is no ``Authorization: Bearer`` header
    Returns:
        str : the string that is after the bearer prefix
    """
    if auth_header is None:
        raise _not_authenticated
    return auth_header.credentials


def get_optional_bearer(
    auth_header: Annotated[HTTPAuthorizationCredentials | None, Depends(_security)],
) -> str | None:
    """The bearer credentials, or None if there is no ``Authorization: Bearer``."""
    return None if auth_header is None else auth_header.credentials


def require_credentials(credentials: str | None) -> str:
    """Returns ``credentials``, or raises 401 if there are none."""
    if credentials is None:
        raise _not_authenticated
    return credentials


def is_jwt_shaped(token: str) -> bool:
    """Returns True if the token has the header.payload.signature JWT shape."""
    return _JWT_SHAPE.fullmatch(token) is not None


def _invalid_token(e: Exception) -> HTTPException:
    logger.warning(f"Rejected bearer token that failed JWT validation: {e}")
    return HTTPException(
        status_code=401,
        detail="Invalid or expired token",
        headers={"WWW-Authenticate": "Bearer"},
    )


def _reject_disabled_user(user: User) -> User:
    """Returns ``user``, or raises 403 if an admin has disabled them.

    403, not 401: the admin app answers 401 with a new login, which would
    loop. Access keys of agents the user owns keep working (spec decision 3).
    """
    if user.disabled:
        raise HTTPException(status_code=403, detail=USER_DISABLED_DETAIL)
    return user


def get_optional_user(
    authorize: Annotated[str, Depends(get_auth)],
) -> User | str:
    """Resolves the bearer string to a user, or returns it as an access key.

    JWT-shaped strings are always validated as user tokens; only strings that are
    not JWT-shaped are treated as access keys.

    Args:
        authorize (Annotated[str, Depends): the string from the authorization headers

    Raises:
        HTTPException: 401 if a JWT-shaped token fails validation (expired, bad
            signature, identity provider unreachable)
        HTTPException: 403 if the user has been disabled by an admin

    Returns:
        User | str: the authenticated user, or the string as an access key
    """
    if not is_jwt_shaped(authorize):
        return authorize
    try:
        user = auth_service.get_authenticated_user(authorize)
    except HTTPException:
        raise
    except Exception as e:
        raise _invalid_token(e) from e
    return _reject_disabled_user(user)


def require_user(maybe_user: Annotated[User | str, Depends(get_optional_user)]) -> User:
    """Enforces the authorization header to be a user.

    Args:
        maybe_user (Annotated[User  |  str, Depends): The authorization header

    Raises:
        HTTPException: 403, if the token is not a active user token

    Returns:
        User: The typecasting to user
    """
    if not isinstance(maybe_user, User):
        raise HTTPException(
            status_code=403, detail="You need to be a user to access this path"
        )
    return maybe_user


def _user_with_roles(authorize: str) -> tuple[User, frozenset[str]]:
    """Validates a JWT-shaped user token and returns the user and its realm roles.

    Raises:
        HTTPException: 401 if the token fails validation
        HTTPException: 403 if the user has been disabled by an admin
    """
    try:
        user, roles = auth_service.get_authenticated_user_with_roles(authorize)
    except HTTPException:
        raise
    except Exception as e:
        raise _invalid_token(e) from e
    return _reject_disabled_user(user), roles


def get_user_with_roles(
    authorize: Annotated[str, Depends(get_auth)],
) -> tuple[User, frozenset[str]]:
    """Like ``require_user``, and also returns the token's realm roles.

    Raises:
        HTTPException: 403 if the bearer is not a user token (an access key)
        HTTPException: 401 if the user token fails validation
    """
    if not is_jwt_shaped(authorize):
        raise HTTPException(
            status_code=403, detail="You need to be a user to access this path"
        )
    return _user_with_roles(authorize)


def require_admin(authorize: Annotated[str, Depends(get_auth)]) -> User:
    """Requires a user token that carries the ``ragdoll-admin`` realm role.

    The role is read from the token on every request, so removing it in
    Keycloak takes effect with the next token.

    Raises:
        HTTPException: 403 if the bearer is not a user token (an access key)
        HTTPException: 401 if the user token fails validation
        HTTPException: 403 if the token lacks the admin role

    Returns:
        User: the admin user
    """
    if not is_jwt_shaped(authorize):
        raise HTTPException(
            status_code=403, detail="Admin access requires a user login"
        )
    user, roles = _user_with_roles(authorize)
    if ADMIN_ROLE not in roles:
        raise HTTPException(status_code=403, detail="Admin role required")
    return user


def require_user_has_agent_ownership(
    agent_id: str, user: Annotated[User, Depends(require_user)]
) -> Literal[True]:
    """Ensures the user has ownership of a specific agent_id.

    Args:
        agent_id (str): the agent_id
        user (Annotated[User, Depends): the user fetched from the authorization header

    Raises:
        HTTPException: 404 if the agent can not be found in the owner

    Returns:
        Literal[True]: _description_
    """
    if agent_id not in user.owned_agents:
        raise _agent_not_found
    return True


def require_user_has_agent_access(
    agent_id: str, user: Annotated[User, Depends(require_user)]
) -> Literal[True]:
    """Checks if a user has access.

    Throws 404 if the user does not have access and returns True else.

    Args:
        agent_id (str): the id of the agent
        user (User): The user that wants to access the
    Raises:
        HTTPException: 404 if the agent can not be found or the
    Returns:
        Literal[True]: Returns true if the
    """
    if not (
        agent_id in user.collaborating_agents
        or require_user_has_agent_ownership(agent_id, user)
    ):
        raise _agent_not_found
    return True


def agent_disabled_error() -> HTTPException:
    """403 for any use of an agent that an admin has disabled."""
    return HTTPException(status_code=403, detail=DISABLED_DETAIL)


def require_agent_enabled(agent: Agent) -> Agent:
    """Returns ``agent``, or raises 403 if an admin has disabled it."""
    if agent.disabled_by_admin:
        raise agent_disabled_error()
    return agent


def key_is_for_disabled_agent(agent_id: str, access_key: str) -> bool:
    """After ``authenticate`` failed: was the key valid, but the agent disabled?

    Only a valid key learns that the agent is disabled.
    """
    return access_service.check_key(agent_id, access_key) is KeyCheck.AGENT_DISABLED


def agent_with_id(agent_id: str) -> Agent:
    """Can be used as a dependency with the argument "agent_id".

    Args:
        agent_id (str): A agent ID

    Raises:
        HTTPException: 404 if agent can not be found.

    Returns:
        Agent: the agent with the specific id.
    """
    agent = agent_dao.get_agent_by_id(agent_id)
    if agent == None:
        raise _agent_not_found
    return agent


def has_agent_call_access(
    agent_id: str, authorize: Annotated[User | str, Depends(get_optional_user)]
) -> Agent:
    """Checks if an access key or a user has call access to the agent.

    Args:
        agent_id (str): the agent id
        authorize (Annotated[User | str, Depends): the user, or the access key

    Users still get a disabled agent (owners may fix it, spec decision 2);
    routes that use the agent check ``require_agent_enabled`` themselves.

    Raises:
        HTTPException: 403 if the access key is not valid for the agent, or
            (with ``DISABLED_DETAIL``) if it is valid but the agent is disabled
        HTTPException: 404 if the user has no access to the agent, or it does not exist

    Returns:
        Agent: The agent they have access to
    """
    if isinstance(authorize, User):
        require_user_has_agent_access(agent_id, authorize)
    elif not access_service.authenticate(agent_id, authorize):
        if key_is_for_disabled_agent(agent_id, authorize):
            raise agent_disabled_error()
        raise _not_authorized
    return agent_with_id(agent_id)


def _user_or_key_agent(authorize: User | str, x_agent_id: str | None) -> User | Agent:
    if isinstance(authorize, User):
        return authorize
    if not x_agent_id:
        raise HTTPException(
            status_code=401,
            detail="An access key must be sent with an X-Agent-Id header",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return has_agent_call_access(x_agent_id, authorize)


def require_user_or_access_key(
    authorize: Annotated[User | str, Depends(get_optional_user)],
    x_agent_id: Annotated[str | None, Header()] = None,
) -> User | Agent:
    """Requires a user token, or an access key for the agent in ``X-Agent-Id``.

    The credentials come from the ``Authorization: Bearer`` header. A JWT-shaped
    token must be a valid user token. Anything else is treated as an access key
    and checked against the agent named in the ``X-Agent-Id`` header.

    Args:
        authorize (User | str): the user, or the bearer string as an access key
        x_agent_id (str | None): the agent id from the ``X-Agent-Id`` header

    Raises:
        HTTPException: 401 if the credentials are missing, the user token is
            invalid, or an access key is sent without an ``X-Agent-Id`` header
        HTTPException: 403 if the access key is not valid for the agent

    Returns:
        User | Agent: the authenticated user, or the agent the key unlocks
    """
    return _user_or_key_agent(authorize, x_agent_id)


def require_speech_access(
    credentials: Annotated[str | None, Depends(get_optional_bearer)],
    x_agent_id: Annotated[str | None, Header()] = None,
) -> User | Agent | None:
    """``require_user_or_access_key`` unless PUBLIC_SPEECH_ENDPOINTS is set.

    Only for the speech and translation routes, which XR/Unity clients may call
    without credentials when the deployment opts in.

    Returns:
        User | Agent | None: None when the routes are public
    """
    if Config().PUBLIC_SPEECH_ENDPOINTS:
        return None
    # Not Depends(require_user_or_access_key): that would 401 before the
    # PUBLIC_SPEECH_ENDPOINTS check.
    authorize = get_optional_user(require_credentials(credentials))
    return _user_or_key_agent(authorize, x_agent_id)
