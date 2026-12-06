"""Channel configuration (``channels.toml``): where the service is and which chat places
reach which agents. It holds the names of environment variables, never a credential."""

import ipaddress
import tomllib
from pathlib import Path
from typing import Self
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, model_validator

__all__ = ["ChannelsConfig", "ServiceConfig", "SlackConfig", "SlackPlace", "load_channels"]

_ENV = r"^[A-Z][A-Z0-9_]*$"


class ServiceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    url: str
    """The stateway service, such as ``https://stateway.example.internal``."""
    token_env: str = Field(pattern=_ENV)
    """The variable holding this channel's credential: a caller with ``relays_users``."""
    allow_plain_http: bool = False
    """Allow ``http://`` to a loopback address, for local development."""

    @model_validator(mode="after")
    def _transport_is_protected(self) -> Self:
        parts = urlsplit(self.url)
        if parts.scheme == "https" and parts.hostname:
            return self
        if parts.scheme == "http" and self.allow_plain_http and _is_loopback(parts.hostname):
            return self
        raise ValueError("service.url must be https, or loopback http with allow_plain_http")


def _is_loopback(host: str | None) -> bool:
    if host is None:
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


class SlackPlace(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    agent: str = Field(min_length=1, max_length=128)
    """The agent that answers here."""


class SlackConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    app_token_env: str = Field(pattern=_ENV)
    """The variable holding the app-level token (``xapp-``) that opens the connection."""
    bot_token_env: str = Field(pattern=_ENV)
    """The variable holding the bot token (``xoxb-``)."""
    workspace: str = Field(pattern=r"^T[A-Z0-9]+$")
    """The one workspace this channel serves, by team ID. Events from any other are dropped."""
    channels: dict[str, SlackPlace] = Field(default_factory=dict)
    """Channel ID to the agent that answers when the app is mentioned there."""
    direct_messages: SlackPlace | None = None
    """The agent that answers direct messages. None leaves them unanswered."""

    @model_validator(mode="after")
    def _reaches_an_agent(self) -> Self:
        if not self.channels and self.direct_messages is None:
            raise ValueError("slack needs at least one channel or direct_messages")
        for channel in self.channels:
            if channel[:1] not in {"C", "G"} or not channel.isalnum() or not channel.isupper():
                raise ValueError(f"{channel!r} is not a Slack channel ID")
        return self


class ChannelsConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    service: ServiceConfig
    slack: SlackConfig


def load_channels(path: Path) -> ChannelsConfig:
    with path.open("rb") as stream:
        return ChannelsConfig.model_validate(tomllib.load(stream))
