"""The Slack channel: a mention or a direct message becomes a run for the person who wrote it.

The channel holds no policy and stores nothing. A thread is the conversation: its earlier
messages are read from Slack each time, and a run's text is held only until it is posted.
"""

import asyncio
import html
import logging
import re
import time
from collections import OrderedDict
from collections.abc import Mapping, Sequence
from typing import Any, Protocol

from .config import SlackConfig
from .service import Refused, Service, Turn

__all__ = ["ANSWER_EVENT", "INTENT_ACTION", "SlackApi", "SlackChannel"]

_log = logging.getLogger("stateway.channels.slack")

ANSWER_EVENT = "stateway_answer"
"""Message metadata on an agent's answer, so a thread's history takes answers and leaves out
this channel's notices."""

INTENT_ACTION = "stateway_intent"
"""The action ID of a button that chooses a message's intent. Its value is the message's
timestamp and the intent, joined by ``|``."""

_SECTION_CHARS = 2900
_MAX_SECTIONS = 12
_HISTORY_TURNS = 60
_REMEMBERED = 2000
_USER_SECONDS = 600
_CONCURRENT = 8


class SlackApi(Protocol):
    """The Slack Web API calls the channel makes. Each blocks, so it runs in a thread."""

    def identity(self) -> Mapping[str, Any]:
        """``auth.test``: this app's ``team_id`` and ``user_id``."""
        ...

    def user(self, user_id: str) -> Mapping[str, Any]:
        """``users.info``: the ``user`` object, with the email in its profile."""
        ...

    def replies(self, channel: str, thread_ts: str) -> Sequence[Mapping[str, Any]]:
        """``conversations.replies`` with message metadata, oldest first."""
        ...

    def post(
        self,
        channel: str,
        thread_ts: str,
        text: str,
        blocks: Sequence[Mapping[str, Any]],
        metadata: Mapping[str, Any] | None,
    ) -> None:
        """``chat.postMessage`` into the thread."""
        ...

    def update(self, channel: str, ts: str, text: str, blocks: Sequence[Mapping[str, Any]]) -> None:
        """``chat.update``: replace one of this app's messages."""
        ...


class SlackChannel:
    def __init__(self, config: SlackConfig, api: SlackApi, service: Service) -> None:
        self._config = config
        self._api = api
        self._service = service
        self._bot_user = ""
        self._seen: OrderedDict[tuple[str, str], None] = OrderedDict()
        self._threads: OrderedDict[tuple[str, str], None] = OrderedDict()
        """Threads this process has answered in. A reply there continues the conversation
        without a mention; after a restart, a mention starts it again."""
        self._users: dict[str, tuple[float, str | None]] = {}
        self._slots = asyncio.Semaphore(_CONCURRENT)

    async def start(self) -> None:
        """Check that the bot token belongs to the configured workspace."""
        identity = await asyncio.to_thread(self._api.identity)
        if identity.get("team_id") != self._config.workspace:
            raise RuntimeError("The Slack bot token is for a different workspace")
        bot_user = identity.get("user_id")
        if not isinstance(bot_user, str) or not bot_user:
            raise RuntimeError("Slack did not say which user this app is")
        self._bot_user = bot_user

    async def handle(self, payload: Mapping[str, Any]) -> None:
        """Handle one Events API payload. Anything unexpected is dropped, never answered."""
        event = payload.get("event")
        if payload.get("team_id") != self._config.workspace or not isinstance(event, dict):
            return
        kind = event.get("type")
        if kind not in {"app_mention", "message"} or event.get("subtype") or event.get("bot_id"):
            return
        channel, ts, user, text = (
            _text(event.get(key)) for key in ("channel", "ts", "user", "text")
        )
        if not (channel and ts and user and text):
            return
        if user == self._bot_user:
            return
        thread = _text(event.get("thread_ts")) or ts
        direct = kind == "message" and event.get("channel_type") == "im"
        place = self._config.direct_messages if direct else self._config.channels.get(channel)
        if place is None:
            return
        mentioned = f"<@{self._bot_user}>" in text
        if kind == "message" and not direct:
            # A mention also arrives as app_mention. Other channel messages count only as
            # replies in a thread this channel is already answering in.
            if mentioned or (channel, thread) not in self._threads:
                return
        if not _remember(self._seen, (channel, ts)):
            return
        async with self._slots:
            try:
                await self._answer(place.agent, channel, thread, ts, user, text)
            except Exception as error:
                # The type only: an error may quote a message.
                _log.error("slack event failed: %s", type(error).__name__)
                await self._notice(channel, thread, "Something went wrong, so I didn't answer.")

    async def _answer(
        self, agent: str, channel: str, thread: str, ts: str, user: str, text: str
    ) -> None:
        person = await self._person(user)
        if person is None:
            await self._notice(
                channel,
                thread,
                "I can only act for full members of this workspace with a confirmed email address.",
            )
            return
        prompt = self._plain(text)
        if not prompt:
            return
        await self._run(agent, channel, thread, ts, person, prompt)

    async def _run(
        self,
        agent: str,
        channel: str,
        thread: str,
        ts: str,
        person: str,
        prompt: str,
        intent: str | None = None,
    ) -> None:
        """Start a run for ``person`` on the message at ``ts`` and post its answer."""
        history = await self._history(channel, thread, ts) if thread != ts else []
        started = await self._service.start(agent, person, prompt, history, intent=intent)
        if isinstance(started, Refused):
            if started.code == "intent_unconfirmed" and started.candidates and intent is None:
                text = "I can't tell which kind of task this is. Which one do you mean?"
                await asyncio.to_thread(
                    self._api.post, channel, thread, text, _choices(text, ts, started), None
                )
            else:
                await self._notice(channel, thread, _refusal(started))
            return
        pieces: list[str] = []
        calls: list[str] = []
        end_reason = "error"
        async for event in self._service.events(started.run_id, person):
            match event.get("type"):
                case "text":
                    pieces.append(str(event.get("text", "")))
                case "tool_call":
                    calls.append(_call_line(event))
                case "run_ended":
                    end_reason = str(event.get("end_reason", "error"))
        answer = "".join(pieces).strip()
        if end_reason != "completed" or not answer:
            notice = f"The run ended without a full answer ({end_reason})."
            answer = f"{answer}\n\n{notice}" if answer else notice
        _remember(self._threads, (channel, thread))
        await asyncio.to_thread(
            self._api.post,
            channel,
            thread,
            _fallback(answer),
            _blocks(answer, calls),
            {"event_type": ANSWER_EVENT, "event_payload": {"run_id": started.run_id}},
        )

    async def interact(self, payload: Mapping[str, Any]) -> None:
        """Handle a click on one of this channel's buttons. Only the person who asked may
        choose the intent of their own message."""
        team, user, place, message = (
            _fields(payload.get(key)) for key in ("team", "user", "channel", "message")
        )
        actions = payload.get("actions")
        if payload.get("type") != "block_actions" or not isinstance(actions, list):
            return
        if team.get("id") != self._config.workspace or len(actions) != 1:
            return
        action = _fields(actions[0])
        channel, clicker = _text(place.get("id")), _text(user.get("id"))
        asked, _, intent = _text(action.get("value")).partition("|")
        prompt_ts, thread = _text(message.get("ts")), _text(message.get("thread_ts"))
        if not _text(action.get("action_id")).startswith(INTENT_ACTION):
            return
        if message.get("user") != self._bot_user:
            return
        if not (channel and clicker and asked and intent and prompt_ts and thread):
            return
        direct = channel.startswith("D")
        target = self._config.direct_messages if direct else self._config.channels.get(channel)
        if target is None:
            return
        async with self._slots:
            try:
                await self._choose(target.agent, channel, thread, prompt_ts, asked, clicker, intent)
            except Exception as error:
                _log.error("slack click failed: %s", type(error).__name__)
                await self._notice(channel, thread, "Something went wrong, so I didn't answer.")

    async def _choose(
        self,
        agent: str,
        channel: str,
        thread: str,
        prompt_ts: str,
        asked: str,
        clicker: str,
        intent: str,
    ) -> None:
        # The channel keeps no conversation, so the message is read from Slack again.
        messages = await asyncio.to_thread(self._api.replies, channel, thread)
        original = next((m for m in messages if m.get("ts") == asked), None)
        if original is None or original.get("user") != clicker or original.get("bot_id"):
            return
        person = await self._person(clicker)
        prompt = self._plain(_text(original.get("text")))
        if person is None or not prompt:
            return
        if not _remember(self._seen, (channel, f"choice:{prompt_ts}")):
            return
        chosen = f"Task: {intent}"
        await asyncio.to_thread(self._api.update, channel, prompt_ts, chosen, _blocks(chosen, []))
        await self._run(agent, channel, thread, asked, person, prompt, intent)

    async def _person(self, user: str) -> str | None:
        """The email of a full workspace member, or None for anyone else."""
        cached = self._users.get(user)
        now = time.monotonic()
        if cached is not None and cached[0] > now:
            return cached[1]
        info = await asyncio.to_thread(self._api.user, user)
        profile = info.get("profile")
        email = profile.get("email") if isinstance(profile, dict) else None
        barred = (
            "deleted",
            "is_bot",
            "is_app_user",
            "is_restricted",
            "is_ultra_restricted",
            "is_stranger",
        )
        eligible = (
            info.get("team_id") == self._config.workspace
            and not any(info.get(flag) for flag in barred)
            and info.get("is_email_confirmed") is True
            and isinstance(email, str)
            and re.fullmatch(r"[\x21-\x7e]{3,256}", email) is not None
            and "@" in email
        )
        person = email.lower() if eligible and isinstance(email, str) else None
        if len(self._users) >= _REMEMBERED:
            self._users.clear()
        self._users[user] = (now + _USER_SECONDS, person)
        return person

    async def _history(self, channel: str, thread: str, ts: str) -> list[Turn]:
        """Earlier text in the thread: what people wrote, and this agent's answers."""
        messages = await asyncio.to_thread(self._api.replies, channel, thread)
        turns: list[Turn] = []
        for message in messages:
            text, when = message.get("text"), message.get("ts")
            if not isinstance(text, str) or not isinstance(when, str) or _before(ts, when):
                continue
            if message.get("user") == self._bot_user or message.get("bot_id"):
                metadata = message.get("metadata")
                answered = isinstance(metadata, dict) and metadata.get("event_type") == ANSWER_EVENT
                if answered and message.get("user") == self._bot_user and text.strip():
                    turns.append(Turn("assistant", html.unescape(text).strip()))
            elif not message.get("subtype") and (plain := self._plain(text)):
                turns.append(Turn("user", plain))
        return turns[-_HISTORY_TURNS:]

    def _plain(self, text: str) -> str:
        return html.unescape(text.replace(f"<@{self._bot_user}>", " ")).strip()

    async def _notice(self, channel: str, thread: str, text: str) -> None:
        try:
            await asyncio.to_thread(self._api.post, channel, thread, text, _blocks(text, []), None)
        except Exception as error:
            _log.error("slack notice failed: %s", type(error).__name__)


def _text(value: object) -> str:
    return value if isinstance(value, str) else ""


def _fields(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, dict) else {}


def _remember(seen: OrderedDict[tuple[str, str], None], key: tuple[str, str]) -> bool:
    """Record ``key``; False when it was already there. The oldest are forgotten."""
    if key in seen:
        return False
    seen[key] = None
    while len(seen) > _REMEMBERED:
        seen.popitem(last=False)
    return True


def _before(ts: str, other: str) -> bool:
    """Whether message ``ts`` is at or before ``other``. Slack timestamps are decimals."""
    try:
        return float(ts) <= float(other)
    except ValueError:
        return True


def _refusal(refused: Refused) -> str:
    match refused.code:
        case "intent_unconfirmed":
            names = ", ".join(refused.candidates) or "more than one task"
            return f"I couldn't tell which kind of task this is ({names}), so I didn't start."
        case "intent_refused":
            return "That isn't something I'm set up to do here."
        case "forbidden" | "agent_not_permitted":
            return "You aren't allowed to ask this agent."
        case "too_many_runs" | "too_many_runs_for_owner":
            return "I'm busy with other requests. Try again in a moment."
        case _:
            return f"I couldn't start ({refused.code})."


def _choices(text: str, ts: str, refused: Refused) -> list[dict[str, Any]]:
    """One button per candidate intent, each naming the message it is for."""
    buttons = [
        {
            "type": "button",
            "action_id": INTENT_ACTION if index == 0 else f"{INTENT_ACTION}_{index}",
            "text": {"type": "plain_text", "text": intent[:75], "emoji": False},
            "value": f"{ts}|{intent}",
        }
        for index, intent in enumerate(refused.candidates[:5])
    ]
    return [*_blocks(text, []), {"type": "actions", "elements": buttons}]


def _call_line(event: Mapping[str, Any]) -> str:
    decision = event.get("decision")
    fields = decision if isinstance(decision, dict) else {}
    outcome = "allowed" if event.get("executed") is True else "denied"
    reason = fields.get("reason_code")
    detail = f" ({reason})" if outcome == "denied" and isinstance(reason, str) else ""
    recorded = fields.get("decision_id", "unrecorded")
    return f"{event.get('tool', 'tool')}: {outcome}{detail}, {recorded}"


def _fallback(text: str) -> str:
    """The message's plain text, which Slack shows in notifications and returns in a thread's
    history. Escaped so that model text can't mention people or channels."""
    return html.escape(text[: _SECTION_CHARS * _MAX_SECTIONS], quote=False)


def _blocks(text: str, calls: Sequence[str]) -> list[dict[str, Any]]:
    """Model text as plain text, never Slack markup, then one line per tool call."""
    shown = text[: _SECTION_CHARS * _MAX_SECTIONS]
    blocks: list[dict[str, Any]] = [
        {
            "type": "section",
            "text": {
                "type": "plain_text",
                "text": shown[start : start + _SECTION_CHARS],
                "emoji": False,
            },
        }
        for start in range(0, len(shown), _SECTION_CHARS)
    ]
    if calls:
        lines = "\n".join(calls)[:_SECTION_CHARS]
        blocks.append(
            {"type": "context", "elements": [{"type": "plain_text", "text": lines, "emoji": False}]}
        )
    return blocks
