"""Run the Slack channel: one outbound Socket Mode connection, and calls to the service."""

import asyncio
import logging
import signal
from collections.abc import Mapping, Sequence
from concurrent.futures import Future
from typing import Any

from slack_sdk import WebClient
from slack_sdk.socket_mode import SocketModeClient
from slack_sdk.socket_mode.request import SocketModeRequest
from slack_sdk.socket_mode.response import SocketModeResponse

from .config import ChannelsConfig
from .service import Service
from .slack import SlackChannel

__all__ = ["WebApi", "run_slack"]

_log = logging.getLogger("stateway.channels.slack")
_REPLY_PAGE = 200


class WebApi:
    """:class:`~stateway_channels.slack.SlackApi` over the Slack Web API."""

    def __init__(self, client: WebClient) -> None:
        self._client = client

    def identity(self) -> Mapping[str, Any]:
        return dict(self._client.auth_test().data)  # type: ignore[arg-type]

    def user(self, user_id: str) -> Mapping[str, Any]:
        user = self._client.users_info(user=user_id).get("user")
        return user if isinstance(user, dict) else {}

    def replies(self, channel: str, thread_ts: str) -> Sequence[Mapping[str, Any]]:
        reply = self._client.conversations_replies(
            channel=channel, ts=thread_ts, include_all_metadata=True, limit=_REPLY_PAGE
        )
        messages = reply.get("messages")
        return [m for m in messages if isinstance(m, dict)] if isinstance(messages, list) else []

    def post(
        self,
        channel: str,
        thread_ts: str,
        text: str,
        blocks: Sequence[Mapping[str, Any]],
        metadata: Mapping[str, Any] | None,
    ) -> None:
        self._client.chat_postMessage(
            channel=channel,
            thread_ts=thread_ts,
            text=text,
            blocks=[dict(block) for block in blocks],
            metadata=dict(metadata) if metadata is not None else None,
            # Text is shown as written: no mentions, links or previews made from it.
            parse="none",
            link_names=False,
            unfurl_links=False,
            unfurl_media=False,
        )

    def update(self, channel: str, ts: str, text: str, blocks: Sequence[Mapping[str, Any]]) -> None:
        self._client.chat_update(
            channel=channel,
            ts=ts,
            text=text,
            blocks=[dict(block) for block in blocks],
            parse="none",
        )


async def run_slack(config: ChannelsConfig, environ: Mapping[str, str]) -> None:
    """Serve the configured workspace until interrupted. Raises :class:`ValueError` when a
    credential's variable is unset."""
    tokens = {
        name: environ.get(name, "")
        for name in (
            config.service.token_env,
            config.slack.app_token_env,
            config.slack.bot_token_env,
        )
    }
    if missing := sorted(name for name, value in tokens.items() if not value):
        raise ValueError(f"Set {', '.join(missing)}")
    service = Service(config.service.url, tokens[config.service.token_env])
    web = WebClient(token=tokens[config.slack.bot_token_env])
    channel = SlackChannel(config.slack, WebApi(web), service)
    await channel.start()
    loop = asyncio.get_running_loop()
    stopped = asyncio.Event()

    def done(future: Future[None]) -> None:
        if not future.cancelled() and (error := future.exception()) is not None:
            _log.error("slack event failed: %s", type(error).__name__)

    def listen(client: SocketModeClient, request: SocketModeRequest) -> None:
        # Acknowledge first: Slack sends the event again if it waits more than seconds.
        client.send_socket_mode_response(SocketModeResponse(envelope_id=request.envelope_id))
        if not isinstance(request.payload, dict):
            return
        if request.type == "events_api":
            work = channel.handle(request.payload)
        elif request.type == "interactive":
            work = channel.interact(request.payload)
        else:
            return
        asyncio.run_coroutine_threadsafe(work, loop).add_done_callback(done)

    socket = SocketModeClient(app_token=tokens[config.slack.app_token_env], web_client=web)
    socket.socket_mode_request_listeners.append(listen)  # type: ignore[arg-type]
    for signum in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(signum, stopped.set)
    try:
        await asyncio.to_thread(socket.connect)
        _log.info("slack channel connected to workspace %s", config.slack.workspace)
        await stopped.wait()
    finally:
        await asyncio.to_thread(socket.close)
        await service.aclose()
