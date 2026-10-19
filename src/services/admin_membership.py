"""Admin changes to who is on an agent, and to its access keys.

Mirrors the owner's membership semantics (src/routes/agents.py) without the
owner-only checks. Each function returns the data the route needs for its
audit entry; the route writes the audit.
"""

from fastapi import HTTPException

from src.globals import access_service, agent_dao, user_dao
from src.models.agent import Agent
from src.models.users.user import User


def _agent(agent_id: str) -> Agent:
    agent = agent_dao.get_agent_by_id(agent_id)
    if agent is None:
        raise HTTPException(status_code=404, detail="Agent not found")
    return agent


def _user(user_id: str) -> User:
    user = user_dao.get_user_by_id(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


def transfer_owner(
    agent_id: str, user_id: str, keep_previous_owner: bool
) -> tuple[Agent, User | None, User]:
    """Make ``user_id`` the owner; returns (agent, previous owner, new owner).

    Raises:
        HTTPException: 404 if the agent or user is unknown, 400 if the user
            already owns the agent
    """
    agent = _agent(agent_id)
    new_owner = _user(user_id)
    if agent_id in new_owner.owned_agents:
        raise HTTPException(status_code=400, detail="User already owns this agent")
    previous_owners = [
        user
        for user in user_dao.get_users_with_agent(agent_id)
        if agent_id in user.owned_agents and user.id != new_owner.id
    ]
    # Save the new owner first: if a later write fails, the agent has two
    # owners rather than none.
    new_owner.collaborating_agents = [
        a for a in new_owner.collaborating_agents if a != agent_id
    ]
    new_owner.owned_agents.append(agent_id)
    user_dao.set_user(new_owner)
    for user in previous_owners:
        user.owned_agents = [a for a in user.owned_agents if a != agent_id]
        if keep_previous_owner and agent_id not in user.collaborating_agents:
            user.collaborating_agents.append(agent_id)
        user_dao.set_user(user)
    previous = previous_owners[0] if previous_owners else None
    return agent, previous, new_owner


def add_collaborator(agent_id: str, user_id: str) -> tuple[Agent, User]:
    """Add ``user_id`` as collaborator (no change if they already are one).

    Raises:
        HTTPException: 404 if the agent or user is unknown, 400 if the user
            owns the agent
    """
    agent = _agent(agent_id)
    user = _user(user_id)
    if agent_id in user.owned_agents:
        raise HTTPException(status_code=400, detail="User already owns this agent")
    if agent_id not in user.collaborating_agents:
        user.collaborating_agents.append(agent_id)
        user_dao.set_user(user)
    return agent, user


def remove_collaborator(agent_id: str, user_id: str) -> tuple[Agent, User]:
    """Remove a collaborator.

    Raises:
        HTTPException: 404 if the agent or user is unknown, 400 if the user is
            not a collaborator
    """
    agent = _agent(agent_id)
    user = _user(user_id)
    if agent_id not in user.collaborating_agents:
        raise HTTPException(status_code=400, detail="User is not a collaborator")
    user.collaborating_agents = [a for a in user.collaborating_agents if a != agent_id]
    user_dao.set_user(user)
    return agent, user


def revoke_key(agent_id: str, key_id: str) -> tuple[Agent, str]:
    """Revoke one access key; returns (agent, key name).

    Raises:
        HTTPException: 404 if the agent or key is unknown
    """
    agent = _agent(agent_id)
    key = next((k for k in agent.access_key if k.id == key_id), None)
    if key is None or not access_service.revoke_key(agent_id, key_id):
        raise HTTPException(status_code=404, detail="Access key not found")
    return agent, key.name


def revoke_all_keys(agent_id: str) -> tuple[Agent, int]:
    """Revoke every access key; returns (agent, number revoked)."""
    agent = _agent(agent_id)
    key_ids = [k.id for k in agent.access_key]
    if key_ids:
        access_service.revoke_keys(agent_id, key_ids)
    return agent, len(key_ids)
