from pydantic import BaseModel, Field

from src.models.users.api_key import UserAPIKey


class User(BaseModel):
    """A user in the authenticated by a spesific authentication provider.

    The user system based on using SSO's from different providers, like Google SSO.
    We have our own id to make sure every user has different id's.


    Attributes:
        id: Unique identifier for the user independent of provider
        authentication_provider: who is resposible for authentication this user
        provider_user_id: the id given by the provider
        name: the name of the user
        email: the email of the user
        picture: picture for use on the config site
        owned_agents: the agent_ids of the agents owned by the user
        collaborating_agents: the agent_ids of agents shared with the user
        disabled: set by an admin; the user's tokens are rejected (403). Only
            ``UserDao.set_disabled`` changes it.
    """

    id: str | None = Field(default=None, description="Unique identifier for the user")
    auth_provider: str
    provider_user_id: str
    name: str | None = None
    email: str | None = None
    picture: str | None = None
    owned_agents: list[str] = Field(default_factory=list)
    collaborating_agents: list[str] = Field(default_factory=list)
    api_keys: list[UserAPIKey] = Field(default_factory=list)
    disabled: bool = False

    def add_api_key(self, api_key: UserAPIKey) -> None:
        self.api_keys.append(api_key)

    def remove_api_key(self, api_key_id: str) -> None:
        self.api_keys = [key for key in self.api_keys if key.id != api_key_id]
