"""Run the example agent against central mode, with a real model.

    STATEWAY_TOKEN=... uv run python -m examples.governed_docs.central \\
        --intent answer_question --model qwen3.6:27b "How often does on-call rotate?"

``make agent`` mints the token and runs this for the local stack. The service decides and
records every tool call; this prints each call with the service's decision, then the answer.
Any OpenAI-compatible endpoint works. The default is a local Ollama; for a hosted provider,
pass ``--base-url`` and name the environment variable that holds its key with
``--api-key-env``. The agent token comes from ``STATEWAY_TOKEN``, never the command line.
"""

import argparse
import asyncio
import os
import sys

import httpx2
from pydantic import SecretStr
from stateway_harness import (
    Agent,
    AgentConfig,
    CentralService,
    ModelProvider,
    OpenAICompatibleConfig,
    OpenAICompatibleProvider,
    RunResult,
    Session,
)
from stateway_policy import load_registry
from stateway_telemetry import MemoryTraceSink, TraceRecorder

from .run import AGENT_ID, HERE


async def run_central(
    prompt: str,
    *,
    intent: str,
    token: str,
    model: str,
    provider: ModelProvider,
    url: str = "http://127.0.0.1:8080",
    transport: httpx2.AsyncBaseTransport | None = None,
) -> RunResult:
    record = load_registry(HERE / "registry.toml").agent(AGENT_ID)
    if record is None:
        raise RuntimeError(f"The example registry has no {AGENT_ID}")
    session = Session(intent=intent)
    async with CentralService(url, token=token, session=session, transport=transport) as central:
        agent = Agent(
            provider,
            AgentConfig(
                agent_id=record.agent_id,
                agent_version=record.version,
                model=model,
                persona=record.persona,
                # The service enforces its own pinned bundle; this run doesn't load one.
                policy_bundle_digest="central",
            ),
            tools=central.tools,
            guard=central.guard,
            telemetry=TraceRecorder([MemoryTraceSink()]),
        )
        return await agent.run(prompt, session)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="central")
    parser.add_argument("prompt")
    parser.add_argument("--intent", required=True, help="the intent the token binds")
    parser.add_argument("--model", required=True)
    parser.add_argument("--url", default="http://127.0.0.1:8080")
    parser.add_argument("--base-url", default="http://127.0.0.1:11434/v1", help="model API")
    parser.add_argument("--api-key-env", help="environment variable holding the model API key")
    args = parser.parse_args(argv)
    token = os.environ.get("STATEWAY_TOKEN")
    if not token:
        print("central: set STATEWAY_TOKEN (make agent does this for you)", file=sys.stderr)
        return 2
    key = os.environ.get(args.api_key_env) if args.api_key_env else None
    provider = OpenAICompatibleProvider(
        OpenAICompatibleConfig(
            base_url=args.base_url,
            api_key=SecretStr(key) if key else None,
            timeout_seconds=300,
        )
    )
    print(
        "Running. A write that needs approval waits until an approver decides it:\n"
        '  make approvals ARGS="list", then make approvals ARGS="approve ID --reason ..."\n',
        flush=True,
    )
    result = asyncio.run(
        run_central(
            args.prompt, intent=args.intent, token=token, model=args.model, provider=provider
        )
    )
    for call in result.tool_calls:
        status = "executed" if call.executed else "not run"
        verdict = call.verdict
        print(f"  {call.tool:<10} {status:<8} {verdict.outcome:<8} {verdict.reason_code}")
    if result.error:
        print(f"\nThe run ended with an error: {result.error}", file=sys.stderr)
        return 1
    print(f"\n{result.final_text}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
