"""Provider adapters, prompt rendering and the guarded agent loop."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Literal

import httpx
import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import JsonValue, SecretStr
from stateway_harness import (
    Agent,
    AgentConfig,
    AgentEvent,
    AssistantMessage,
    ChatRequest,
    CompositeToolSource,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    PolicyGuard,
    ProviderError,
    RecordedProvider,
    RecordedResponse,
    Recording,
    RecordingMismatch,
    RunResult,
    Session,
    SkillToolSource,
    TextEmitted,
    ToolCall,
    ToolCallFinished,
    ToolCallProposed,
    ToolDefinition,
    ToolResult,
    UserMessage,
    complete,
    render,
)
from stateway_policy import (
    AgentRecord,
    DecisionLog,
    Intent,
    PolicyDecisionPoint,
    RegistrySnapshot,
    StaticApprover,
    ToolPolicySpec,
    compile_bundle,
    read_decisions,
    verify_decision_log,
)
from stateway_skills import SkillBundle, build_bundle, load_skill, promote
from stateway_telemetry import MemoryTraceSink, ToolCallTraced, TraceRecorder

CONTENT_MARKER = "PROMPT-CONTENT-MARKER"


def sse(*chunks: dict[str, object]) -> bytes:
    body = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
    return body.encode()


@pytest.mark.asyncio
async def test_openai_stream_assembles_split_tool_calls_and_usage() -> None:
    seen: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        assert request.headers["authorization"] == "Bearer key-123"
        return httpx.Response(
            200,
            content=sse(
                {"choices": [{"delta": {"content": "Look"}}]},
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [
                                    {
                                        "index": 0,
                                        "id": "c1",
                                        "function": {"name": "read_doc", "arguments": '{"pa'},
                                    }
                                ]
                            }
                        }
                    ]
                },
                {
                    "choices": [
                        {
                            "delta": {
                                "tool_calls": [{"index": 0, "function": {"arguments": 'th": "a"}'}}]
                            },
                            "finish_reason": "tool_calls",
                        }
                    ]
                },
                {"choices": [], "usage": {"prompt_tokens": 7, "completion_tokens": 3}},
            ),
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        provider = OpenAICompatibleProvider(
            OpenAICompatibleConfig(api_key=SecretStr("key-123")), client=client
        )
        request = ChatRequest(
            model="m",
            messages=(UserMessage(content="hi"),),
            tools=(ToolDefinition(name="read_doc"),),
        )
        end = await complete(provider, request)
    assert end.message.content == "Look" and end.finish_reason == "tool_calls"
    assert end.message.tool_calls == (ToolCall(id="c1", name="read_doc", arguments={"path": "a"}),)
    assert (end.usage.input_tokens, end.usage.output_tokens) == (7, 3)
    assert seen[0]["stream"] is True and seen[0]["tools"]


@pytest.mark.asyncio
async def test_openai_retries_before_streaming_and_hides_credentials() -> None:
    statuses = [503, 200]

    def handler(request: httpx.Request) -> httpx.Response:
        status = statuses.pop(0)
        content = sse({"choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}]})
        return httpx.Response(status, content=content if status == 200 else b"busy")

    config = OpenAICompatibleConfig(api_key=SecretStr("key-123"), retry_base_seconds=0)
    request = ChatRequest(model="m", messages=(UserMessage(content="hi"),))
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert (
            await complete(OpenAICompatibleProvider(config, client=client), request)
        ).message.content == "ok"
    denied = httpx.MockTransport(lambda _: httpx.Response(401, content=b"bad key key-123"))
    async with httpx.AsyncClient(transport=denied) as client:
        with pytest.raises(ProviderError) as error:
            await complete(OpenAICompatibleProvider(config, client=client), request)
    assert error.value.status == 401 and "key-123" not in str(error.value)


@pytest.mark.asyncio
async def test_recording_detects_drift_in_offered_tools() -> None:
    recording = Recording(
        model="m",
        responses=(
            RecordedResponse(expect_tools=("read_doc",), message=AssistantMessage(content="x")),
        ),
    )
    with pytest.raises(RecordingMismatch, match="expected tools"):
        await complete(
            RecordedProvider(recording),
            ChatRequest(model="m", messages=(), tools=(ToolDefinition(name="write_doc"),)),
        )


@given(st.text())
def test_interpolations_cannot_add_prompt_structure(value: str) -> None:
    rendered = render(t"- skill: {value}")
    assert "\n" not in rendered and "```" not in rendered
    assert rendered.startswith("- skill: ")


class FakeTools:
    """Two tools with declared policy inputs. Records what actually executed."""

    def __init__(self) -> None:
        self.executed: list[str] = []

    def definitions(self, agent_id: str) -> list[ToolDefinition]:
        schema: dict[str, JsonValue] = {
            "type": "object",
            "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
            "required": ["path"],
            "additionalProperties": False,
        }
        return [ToolDefinition(name=name, parameters=schema) for name in ("read_doc", "write_doc")]

    def policy_inputs(self, tool: str) -> Mapping[str, Literal["string", "long"]]:
        return {"path": "string"} if tool in {"read_doc", "write_doc"} else {}

    def denial(self, agent_id: str, tool: str) -> tuple[str, str] | None:
        return None

    async def call(
        self, agent_id: str, tool: str, arguments: Mapping[str, JsonValue]
    ) -> ToolResult:
        self.executed.append(tool)
        return ToolResult(content=f"{CONTENT_MARKER} result for {arguments.get('path')}")


def registry() -> RegistrySnapshot:
    return RegistrySnapshot(
        version="1",
        tools=(
            ToolPolicySpec(name="read_doc", inputs={"path": "string"}),
            ToolPolicySpec(name="write_doc", inputs={"path": "string"}),
        ),
        agents=(
            AgentRecord(
                agent_id="docs",
                version="1",
                owner="o",
                persona="Docs helper.",
                risk_tier="low",
                model="m",
                intents=(
                    Intent(name="answer", description="d", actions=("read_doc",)),
                    Intent(
                        name="edit",
                        description="d",
                        actions=("read_doc", "write_doc"),
                        approval_required=("write_doc",),
                    ),
                ),
            ),
        ),
    )


def calls(*items: tuple[str, dict[str, JsonValue]]) -> Recording:
    responses = [
        RecordedResponse(
            message=AssistantMessage(
                tool_calls=(ToolCall(id=f"c{index}", name=name, arguments=args),)
            )
        )
        for index, (name, args) in enumerate(items)
    ]
    responses.append(RecordedResponse(message=AssistantMessage(content="done")))
    return Recording(model="m", responses=tuple(responses))


async def run(
    tmp_path: Path,
    recording: Recording,
    *,
    intent: str = "answer",
    approver: StaticApprover | None = None,
    break_log: bool = False,
    on_behalf_of: str | None = None,
    max_turns: int = 8,
) -> tuple[FakeTools, MemoryTraceSink, list[str], RunResult]:
    bundle = compile_bundle(registry())
    tools = FakeTools()
    sink = MemoryTraceSink()
    log = DecisionLog(tmp_path / "decisions.jsonl")
    if break_log:
        log.path.mkdir()
    agent = Agent(
        RecordedProvider(recording),
        AgentConfig(
            agent_id="docs",
            agent_version="1",
            model="m",
            persona="Docs helper.",
            policy_bundle_digest=bundle.digest,
            max_turns=max_turns,
        ),
        tools=CompositeToolSource([tools]),
        guard=PolicyGuard(PolicyDecisionPoint(bundle), log, approver=approver),
        telemetry=TraceRecorder([sink]),
    )
    session = Session(intent=intent, run_id="r1", on_behalf_of=on_behalf_of)
    result = await agent.run(f"{CONTENT_MARKER} please help", session)
    codes = [record.verdict.reason_code for record in result.tool_calls]
    return tools, sink, codes, result


@pytest.mark.asyncio
async def test_allowed_and_out_of_intent_calls(tmp_path: Path) -> None:
    recording = calls(
        ("read_doc", {"path": "docs/a"}),
        ("write_doc", {"path": "docs/a", "content": CONTENT_MARKER}),
    )
    tools, sink, codes, _ = await run(tmp_path, recording)
    assert tools.executed == ["read_doc"]
    assert codes == ["permitted", "out_of_intent"]
    assert verify_decision_log(tmp_path / "decisions.jsonl") == 2
    traced = [event for event in sink.events if isinstance(event, ToolCallTraced)]
    assert [(e.tool, e.executed, e.reason_code) for e in traced] == [
        ("read_doc", True, "permitted"),
        ("write_doc", False, "out_of_intent"),
    ]
    dumped = "".join(event.model_dump_json() for event in sink.events)
    log_text = (tmp_path / "decisions.jsonl").read_text()
    assert CONTENT_MARKER not in dumped and CONTENT_MARKER not in log_text


@pytest.mark.asyncio
@pytest.mark.parametrize(("approve", "executed"), [(True, ["write_doc"]), (False, [])])
async def test_escalation_goes_to_the_approver(
    tmp_path: Path, approve: bool, executed: list[str]
) -> None:
    approver = StaticApprover(approve=approve, approver="lead")
    tools, _, codes, _ = await run(
        tmp_path, calls(("write_doc", {"path": "docs/a"})), intent="edit", approver=approver
    )
    assert tools.executed == executed and codes == ["approval_required"]
    (record,) = read_decisions(tmp_path / "decisions.jsonl")
    assert record.approval is not None and record.approval.approver == "lead"
    assert record.final_outcome == ("allow" if approve else "deny")


@pytest.mark.asyncio
async def test_unwritable_audit_log_blocks_the_action(tmp_path: Path) -> None:
    tools, _, codes, _ = await run(
        tmp_path, calls(("read_doc", {"path": "docs/a"})), break_log=True
    )
    assert tools.executed == [] and codes == ["audit_unavailable"]


@pytest.mark.asyncio
async def test_invalid_arguments_are_recorded_but_never_reach_tools(tmp_path: Path) -> None:
    """Regression for the review finding: invalid calls used to leave no audit record."""
    tools, _, codes, result = await run(tmp_path, calls(("read_doc", {"path": 3})))
    assert tools.executed == [] and codes == ["invalid_arguments"]
    (record,) = read_decisions(tmp_path / "decisions.jsonl")
    assert record.decision.reason_code == "invalid_arguments"
    assert record.decision.reasons == ("Arguments do not match the tool schema",)
    assert record.request.inputs == {}
    assert "is not of type" in result.tool_calls[0].verdict.message


@pytest.mark.asyncio
async def test_turn_limit_ends_the_run(tmp_path: Path) -> None:
    read: tuple[str, dict[str, JsonValue]] = ("read_doc", {"path": "docs/a"})
    recording = calls(read, read, read)
    _, sink, _, result = await run(tmp_path, recording, max_turns=2)
    assert result.end_reason == "max_turns"
    assert sink.events[-1].type == "run_ended"


@pytest.mark.asyncio
async def test_session_user_reaches_the_decision_log(tmp_path: Path) -> None:
    await run(tmp_path, calls(("read_doc", {"path": "docs/a"})), on_behalf_of="dana@example.com")
    (record,) = read_decisions(tmp_path / "decisions.jsonl")
    assert record.request.on_behalf_of == "dana@example.com"


@pytest.mark.asyncio
async def test_unreadable_skills_hide_host_paths_from_the_model(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Regression for SR-12: a failed skill read returned the filesystem path to the model."""
    skill = load_skill(Path("examples/governed_docs/skills/answer-from-docs"))
    digest = build_bundle(
        [(skill, promote(skill, "domain", approved_by=("reviewer",)))], tmp_path / "bundle"
    )
    source = SkillToolSource(SkillBundle.load(tmp_path / "bundle", expected_digest=digest))
    (tmp_path / "bundle" / "skills" / skill.name / "SKILL.md").unlink()
    with caplog.at_level("WARNING", logger="stateway_harness.tools"):
        result = await source.call("docs", "load_skill", {"skill": skill.name})
    unknown = await source.call("docs", "load_skill", {"skill": "missing"})
    assert result.is_error and result.content == "Skill unavailable: it could not be read"
    assert str(tmp_path) not in result.content
    assert str(tmp_path) in caplog.text
    assert unknown.is_error and unknown.content == "Skill unavailable: Unknown skill 'missing'"


@pytest.mark.asyncio
async def test_history_precedes_the_prompt_and_cannot_carry_tool_calls(tmp_path: Path) -> None:
    bundle = compile_bundle(registry())
    provider = RecordedProvider(calls())
    agent = Agent(
        provider,
        AgentConfig(
            agent_id="docs",
            agent_version="1",
            model="m",
            persona="Docs helper.",
            policy_bundle_digest=bundle.digest,
        ),
        tools=CompositeToolSource([FakeTools()]),
        guard=PolicyGuard(PolicyDecisionPoint(bundle), DecisionLog(tmp_path / "decisions.jsonl")),
        telemetry=TraceRecorder([MemoryTraceSink()]),
    )
    history = (UserMessage(content="earlier question"), AssistantMessage(content="earlier answer"))
    await agent.run("next question", Session(intent="answer"), history=history)
    sent = provider.requests[0].messages
    assert [message.role for message in sent] == ["system", "user", "assistant", "user"]
    assert [message.content for message in sent[1:]] == [
        "earlier question",
        "earlier answer",
        "next question",
    ]
    forged = (AssistantMessage(tool_calls=(ToolCall(id="c0", name="write_doc"),)),)
    with pytest.raises(ValueError, match="only user and assistant text"):
        await agent.run("next question", Session(intent="answer"), history=forged)


@pytest.mark.asyncio
async def test_the_observer_sees_text_and_each_call_before_and_after(tmp_path: Path) -> None:
    bundle = compile_bundle(registry())
    seen: list[AgentEvent] = []
    agent = Agent(
        RecordedProvider(calls(("read_doc", {"path": "a"}), ("write_doc", {"path": "a"}))),
        AgentConfig(
            agent_id="docs",
            agent_version="1",
            model="m",
            persona="Docs helper.",
            policy_bundle_digest=bundle.digest,
        ),
        tools=CompositeToolSource([FakeTools()]),
        guard=PolicyGuard(PolicyDecisionPoint(bundle), DecisionLog(tmp_path / "decisions.jsonl")),
        telemetry=TraceRecorder([MemoryTraceSink()]),
    )
    result = await agent.run("help", Session(intent="answer"), observer=seen.append)
    assert [type(event) for event in seen] == [
        ToolCallProposed,
        ToolCallFinished,
        ToolCallProposed,
        ToolCallFinished,
        TextEmitted,
    ]
    finished = [event for event in seen if isinstance(event, ToolCallFinished)]
    assert [event.record for event in finished] == result.tool_calls
    assert finished[0].record.executed and CONTENT_MARKER in finished[0].content
    assert not finished[1].record.executed and finished[1].content.startswith("Denied:")
