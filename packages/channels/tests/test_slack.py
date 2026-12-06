"""The Slack channel: who it answers, what it sends the service, and what it posts."""

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import httpx2
import pytest
from stateway_channels import (
    ANSWER_EVENT,
    INTENT_ACTION,
    Service,
    SlackChannel,
    SlackConfig,
    load_channels,
)

TEAM, BOT, DANA, CHANNEL = "T1", "UBOT", "UDANA", "C1"
MEMBER = {
    "team_id": TEAM,
    "is_email_confirmed": True,
    "profile": {"email": "Dana@Example.com"},
}
CONFIG = SlackConfig.model_validate(
    {
        "app_token_env": "SLACK_APP_TOKEN",
        "bot_token_env": "SLACK_BOT_TOKEN",
        "workspace": TEAM,
        "channels": {CHANNEL: {"agent": "docs"}},
        "direct_messages": {"agent": "helper"},
    }
)


class FakeSlack:
    def __init__(self, users: Mapping[str, Mapping[str, Any]] | None = None) -> None:
        self.users = dict(users or {DANA: MEMBER})
        self.thread: list[Mapping[str, Any]] = []
        self.posts: list[dict[str, Any]] = []
        self.updates: list[tuple[str, str, str]] = []
        self.lookups = 0

    def identity(self) -> Mapping[str, Any]:
        return {"team_id": TEAM, "user_id": BOT}

    def user(self, user_id: str) -> Mapping[str, Any]:
        self.lookups += 1
        return self.users.get(user_id, {})

    def replies(self, channel: str, thread_ts: str) -> Sequence[Mapping[str, Any]]:
        return self.thread

    def post(
        self,
        channel: str,
        thread_ts: str,
        text: str,
        blocks: Sequence[Mapping[str, Any]],
        metadata: Mapping[str, Any] | None,
    ) -> None:
        self.posts.append(
            {
                "channel": channel,
                "thread_ts": thread_ts,
                "text": text,
                "blocks": list(blocks),
                "metadata": metadata,
            }
        )

    def update(self, channel: str, ts: str, text: str, blocks: Sequence[Mapping[str, Any]]) -> None:
        self.updates.append((channel, ts, text))


class FakeService:
    """Answers ``/v1/runs`` and a run's events, and keeps what it was sent."""

    def __init__(
        self,
        events: Sequence[Mapping[str, Any]] = (),
        refusal: tuple[int, dict[str, Any]] | None = None,
    ) -> None:
        self.events = list(events)
        self.refusal = refusal
        self.requests: list[httpx2.Request] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        if request.method == "POST":
            if self.refusal is not None:
                return httpx2.Response(self.refusal[0], json=self.refusal[1])
            return httpx2.Response(202, json={"run_id": "run_1"})
        stream = "".join(
            f"id: {index}\nevent: {event['type']}\ndata: {json.dumps(event)}\n\n"
            for index, event in enumerate(self.events, 1)
        )
        return httpx2.Response(200, text=stream, headers={"content-type": "text/event-stream"})

    @property
    def started(self) -> list[tuple[str | None, dict[str, Any]]]:
        return [
            (request.headers.get("stateway-on-behalf-of"), json.loads(request.content))
            for request in self.requests
            if request.method == "POST"
        ]


ANSWERED = (
    {"type": "run_started", "sequence": 1},
    {
        "type": "tool_call",
        "sequence": 2,
        "tool": "read_doc",
        "executed": True,
        "decision": {"decision_id": "dec_1", "reason_code": "permitted"},
    },
    {
        "type": "tool_call",
        "sequence": 3,
        "tool": "write_doc",
        "executed": False,
        "decision": {"decision_id": "dec_2", "reason_code": "out_of_intent"},
    },
    {"type": "text", "sequence": 4, "text": "It rotates "},
    {"type": "text", "sequence": 5, "text": "weekly. <!channel> & <@UEVE>"},
    {"type": "run_ended", "sequence": 6, "end_reason": "completed"},
)


async def channel(slack: FakeSlack, service: FakeService) -> SlackChannel:
    client = Service("https://stateway.test", "token", transport=httpx2.MockTransport(service))
    started = SlackChannel(CONFIG, slack, client)
    await started.start()
    return started


def mention(
    text: str = f"<@{BOT}> How often does on-call rotate?", **fields: Any
) -> dict[str, Any]:
    event = {"type": "app_mention", "channel": CHANNEL, "user": DANA, "ts": "10.0", "text": text}
    return {"team_id": TEAM, "event": event | fields}


@pytest.mark.asyncio
async def test_a_mention_becomes_a_run_for_the_person_and_an_answer_in_the_thread() -> None:
    slack, service = FakeSlack(), FakeService(ANSWERED)
    await (await channel(slack, service)).handle(mention())
    # The person is the member's email; the prompt is their text without the mention.
    assert service.started == [
        (
            "dana@example.com",
            {"agent": "docs", "input": "How often does on-call rotate?", "history": []},
        )
    ]
    assert all(
        request.headers["stateway-on-behalf-of"] == "dana@example.com"
        and request.headers["authorization"] == "Bearer token"
        for request in service.requests
    )
    (post,) = slack.posts
    assert (post["channel"], post["thread_ts"]) == (CHANNEL, "10.0")
    assert post["metadata"] == {"event_type": ANSWER_EVENT, "event_payload": {"run_id": "run_1"}}
    answer, calls = post["blocks"]
    # Model text is plain text in the blocks and escaped in the fallback, so it can't
    # mention anyone.
    assert answer["text"] == {
        "type": "plain_text",
        "text": "It rotates weekly. <!channel> & <@UEVE>",
        "emoji": False,
    }
    assert post["text"] == "It rotates weekly. &lt;!channel&gt; &amp; &lt;@UEVE&gt;"
    assert calls["elements"][0]["text"] == (
        "read_doc: allowed, dec_1\nwrite_doc: denied (out_of_intent), dec_2"
    )


@pytest.mark.asyncio
async def test_only_full_members_of_the_workspace_in_configured_places_are_answered() -> None:
    barred: dict[str, Mapping[str, Any]] = {
        "UGUEST": MEMBER | {"is_restricted": True},
        "USINGLE": MEMBER | {"is_ultra_restricted": True},
        "UAPP": MEMBER | {"is_bot": True},
        "UGONE": MEMBER | {"deleted": True},
        "UOTHER": MEMBER | {"team_id": "T2"},
        "UUNCONFIRMED": MEMBER | {"is_email_confirmed": False},
        "UNOEMAIL": {"team_id": TEAM, "is_email_confirmed": True, "profile": {}},
        "UODD": MEMBER | {"profile": {"email": "two words@example.com"}},
        "UNKNOWN": {},
    }
    slack, service = FakeSlack(barred), FakeService(ANSWERED)
    serving = await channel(slack, service)
    for index, user in enumerate(barred):
        await serving.handle(mention(user=user, ts=f"1.{index}"))
    assert service.requests == [] and len(slack.posts) == len(barred)
    assert all("confirmed email" in post["text"] for post in slack.posts)

    slack, service = FakeSlack(), FakeService(ANSWERED)
    serving = await channel(slack, service)
    dropped = [
        mention() | {"team_id": "T2"},
        mention(channel="C2"),
        mention(subtype="message_changed"),
        mention(bot_id="B1"),
        mention(user=BOT),
        mention(text=""),
        mention(type="reaction_added"),
        {"team_id": TEAM},
        # A channel message that isn't a mention, and one in a thread nobody started here.
        mention("hello", type="message", channel_type="channel"),
        mention("hello", type="message", channel_type="channel", thread_ts="5.0"),
    ]
    for payload in dropped:
        await serving.handle(payload)
    assert service.requests == [] and slack.posts == [] and slack.lookups == 0


@pytest.mark.asyncio
async def test_a_thread_is_the_conversation() -> None:
    slack, service = FakeSlack(), FakeService(ANSWERED)
    serving = await channel(slack, service)
    await serving.handle(mention())
    # Slack delivers a mention twice, as app_mention and as message; and may retry.
    await serving.handle(mention())
    await serving.handle(mention(type="message", channel_type="channel"))
    assert len(service.started) == 1 and slack.lookups == 1

    slack.thread = [
        {"ts": "10.0", "user": DANA, "text": f"<@{BOT}> How often does on-call rotate?"},
        {
            "ts": "10.1",
            "user": BOT,
            "bot_id": "B1",
            "text": "It rotates weekly. &lt;!channel&gt;",
            "metadata": {"event_type": ANSWER_EVENT, "event_payload": {}},
        },
        # A notice from this channel, another app's message and a join are not turns.
        {"ts": "10.2", "user": BOT, "bot_id": "B1", "text": "Something went wrong."},
        {
            "ts": "10.3",
            "bot_id": "B9",
            "text": "deploy finished",
            "metadata": {"event_type": ANSWER_EVENT},
        },
        {"ts": "10.4", "user": "UEVE", "subtype": "channel_join", "text": "joined"},
        {"ts": "10.5", "user": "UEVE", "text": "Who is on call &amp; when?"},
        {"ts": "11.0", "user": DANA, "text": "And on holidays?"},
        {"ts": "12.0", "user": DANA, "text": "later"},
    ]
    # A reply in a thread the channel answered in continues it without a mention.
    reply = mention(
        "And on holidays?", type="message", channel_type="channel", ts="11.0", thread_ts="10.0"
    )
    await serving.handle(reply)
    person, body = service.started[1]
    assert (person, body["input"]) == ("dana@example.com", "And on holidays?")
    assert body["history"] == [
        {"role": "user", "content": "How often does on-call rotate?"},
        {"role": "assistant", "content": "It rotates weekly. <!channel>"},
        {"role": "user", "content": "Who is on call & when?"},
    ]
    assert slack.posts[1]["thread_ts"] == "10.0"

    # A direct message needs no mention and goes to its own agent.
    direct = mention("hello", type="message", channel_type="im", channel="D1", ts="20.0")
    await serving.handle(direct)
    assert service.started[2][1]["agent"] == "helper"


@pytest.mark.asyncio
async def test_refusals_and_runs_that_end_badly_are_said_plainly() -> None:
    cases: list[tuple[FakeService, str]] = [
        (
            FakeService(
                refusal=(
                    409,
                    {
                        "error": "intent_unconfirmed",
                        "candidates": [{"intent": "answer"}, {"intent": "edit"}],
                    },
                )
            ),
            "I can't tell which kind of task this is. Which one do you mean?",
        ),
        (
            FakeService(refusal=(403, {"error": "intent_refused"})),
            "That isn't something I'm set up to do here.",
        ),
        (
            FakeService(refusal=(429, {"error": "too_many_runs"})),
            "I'm busy with other requests. Try again in a moment.",
        ),
        (FakeService(refusal=(500, {})), "I couldn't start (unknown)."),
        (
            FakeService(
                [{"type": "text", "text": "Partly"}, {"type": "run_ended", "end_reason": "timeout"}]
            ),
            "Partly\n\nThe run ended without a full answer (timeout).",
        ),
        (
            FakeService([{"type": "run_ended", "end_reason": "completed"}]),
            "The run ended without a full answer (completed).",
        ),
    ]
    for service, expected in cases:
        slack = FakeSlack()
        await (await channel(slack, service)).handle(mention())
        assert [post["text"] for post in slack.posts] == [expected]

    # A failure says nothing about its cause, and the next event is still served.
    slack, service = FakeSlack(), FakeService(ANSWERED)
    serving = await channel(slack, service)
    slack.users = None  # type: ignore[assignment]
    await serving.handle(mention())
    assert [post["text"] for post in slack.posts] == ["Something went wrong, so I didn't answer."]


class ChoosingService(FakeService):
    """Can't choose an intent itself; starts the run once one is named."""

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        unnamed = request.method == "POST" and "intent" not in json.loads(request.content)
        candidates = [{"intent": "answer"}, {"intent": "edit"}]
        self.refusal = (
            (409, {"error": "intent_unconfirmed", "candidates": candidates}) if unnamed else None
        )
        return super().__call__(request)


def click(value: str, **fields: Any) -> dict[str, Any]:
    payload = {
        "type": "block_actions",
        "team": {"id": TEAM},
        "user": {"id": DANA},
        "channel": {"id": CHANNEL},
        "message": {"ts": "10.5", "thread_ts": "10.0", "user": BOT},
        "actions": [{"action_id": f"{INTENT_ACTION}_1", "value": value}],
    }
    return payload | fields


@pytest.mark.asyncio
async def test_the_person_who_asked_chooses_the_intent_with_a_button() -> None:
    slack, service = FakeSlack({DANA: MEMBER, "UEVE": MEMBER}), ChoosingService(ANSWERED)
    serving = await channel(slack, service)
    await serving.handle(mention(f"<@{BOT}> is it wrong? fix it"))
    (asked,) = slack.posts
    buttons = asked["blocks"][-1]["elements"]
    assert [(b["text"]["text"], b["value"]) for b in buttons] == [
        ("answer", "10.0|answer"),
        ("edit", "10.0|edit"),
    ]
    assert len({b["action_id"] for b in buttons}) == 2
    assert all(b["action_id"].startswith(INTENT_ACTION) for b in buttons)
    # Buttons aren't an answer, so they never become history.
    assert asked["metadata"] is None

    slack.thread = [{"ts": "10.0", "user": DANA, "text": f"<@{BOT}> is it wrong? fix it"}]
    ignored = [
        click("10.0|edit", user={"id": "UEVE"}),  # someone else's question
        click("10.0|edit", team={"id": "T2"}),
        click("10.0|edit", channel={"id": "C2"}),
        click("10.0|edit", message={"ts": "10.5", "thread_ts": "10.0", "user": "UEVE"}),
        click("10.0|edit", actions=[{"action_id": "other", "value": "10.0|edit"}]),
        click("9.9|edit"),  # no such message
        click("10.0"),
        click("10.0|edit", type="view_submission"),
    ]
    for payload in ignored:
        await serving.interact(payload)
    assert len(service.started) == 1 and slack.updates == []

    await serving.interact(click("10.0|edit"))
    await serving.interact(click("10.0|answer"))  # a second click changes nothing
    person, body = service.started[1]
    assert (person, body) == (
        "dana@example.com",
        {"agent": "docs", "input": "is it wrong? fix it", "history": [], "intent": "edit"},
    )
    assert len(service.started) == 2
    assert slack.updates == [(CHANNEL, "10.5", "Task: edit")]
    assert slack.posts[1]["metadata"] is not None and slack.posts[1]["thread_ts"] == "10.0"


@pytest.mark.asyncio
async def test_the_bot_token_must_belong_to_the_configured_workspace() -> None:
    slack = FakeSlack()
    slack.identity = lambda: {"team_id": "T2", "user_id": BOT}  # type: ignore[method-assign]
    with pytest.raises(RuntimeError, match="different workspace"):
        await channel(slack, FakeService())


def test_configuration_names_variables_and_refuses_unprotected_services(tmp_path: Path) -> None:
    good = """
[service]
url = "https://stateway.example.internal"
token_env = "STATEWAY_CHANNEL_TOKEN"

[slack]
app_token_env = "SLACK_APP_TOKEN"
bot_token_env = "SLACK_BOT_TOKEN"
workspace = "T0123ABC"
direct_messages = { agent = "docs" }

[slack.channels.C0123ABC]
agent = "docs"
"""
    path = tmp_path / "channels.toml"
    path.write_text(good)
    config = load_channels(path)
    assert config.slack.channels["C0123ABC"].agent == "docs"
    local = 'url = "http://127.0.0.1:8080"\nallow_plain_http = true'
    path.write_text(good.replace('url = "https://stateway.example.internal"', local))
    assert load_channels(path).service.url == "http://127.0.0.1:8080"
    for old, new in (
        ('url = "https://stateway.example.internal"', 'url = "http://stateway.example.internal"'),
        (
            'url = "https://stateway.example.internal"',
            'url = "http://10.0.0.5"\nallow_plain_http = true',
        ),
        ('token_env = "STATEWAY_CHANNEL_TOKEN"', 'token_env = "xoxb-a-real-token"'),
        ('workspace = "T0123ABC"', 'workspace = "acme"'),
        ("[slack.channels.C0123ABC]", "[slack.channels.general]"),
        ('agent = "docs"\n', 'agent = "docs"\ntoken = "secret"\n'),
    ):
        path.write_text(good.replace(old, new))
        with pytest.raises(ValueError):
            load_channels(path)
