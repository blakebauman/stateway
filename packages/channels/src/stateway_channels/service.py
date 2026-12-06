"""The stateway service as a channel sees it: start a run for a person and read its events."""

import json
from collections.abc import AsyncIterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import httpx2

__all__ = ["Refused", "Service", "Started", "Turn"]

_RELAY_HEADER = "stateway-on-behalf-of"


@dataclass(frozen=True, slots=True)
class Turn:
    role: Literal["user", "assistant"]
    content: str


@dataclass(frozen=True, slots=True)
class Started:
    run_id: str


@dataclass(frozen=True, slots=True)
class Refused:
    """The service did not start the run. ``code`` is its error; ``candidates`` are the
    intents to choose from when it could not tell which one fits."""

    status: int
    code: str
    candidates: tuple[str, ...] = ()


class Service:
    """Calls the service as one relaying caller. Every request names the person it is for."""

    def __init__(
        self,
        url: str,
        token: str,
        *,
        transport: httpx2.AsyncBaseTransport | None = None,
    ) -> None:
        self._http = httpx2.AsyncClient(
            base_url=url.rstrip("/"),
            headers={"authorization": f"Bearer {token}"},
            # A run's events stay open while it waits for a model or an approval.
            timeout=httpx2.Timeout(30, read=None),
            transport=transport,
        )

    async def aclose(self) -> None:
        await self._http.aclose()

    async def start(
        self,
        agent: str,
        user: str,
        text: str,
        history: Sequence[Turn] = (),
        *,
        intent: str | None = None,
    ) -> Started | Refused:
        body: dict[str, Any] = {
            "agent": agent,
            "input": text,
            "history": [{"role": turn.role, "content": turn.content} for turn in history],
        }
        if intent is not None:
            body["intent"] = intent
        try:
            reply = await self._http.post("/v1/runs", json=body, headers={_RELAY_HEADER: user})
        except httpx2.HTTPError:
            return Refused(0, "service_unreachable")
        fields = _object(reply)
        run_id = fields.get("run_id")
        if reply.status_code == 202 and isinstance(run_id, str):
            return Started(run_id)
        code = fields.get("error")
        candidates = fields.get("candidates")
        names = tuple(
            item["intent"]
            for item in (candidates if isinstance(candidates, list) else [])
            if isinstance(item, dict) and isinstance(item.get("intent"), str)
        )
        return Refused(reply.status_code, code if isinstance(code, str) else "unknown", names)

    async def events(self, run_id: str, user: str) -> AsyncIterator[Mapping[str, Any]]:
        """The run's events, in order, until it ends. Resumes after a dropped connection."""
        last = 0
        for _ in range(_MAX_RESUMES):
            ended = False
            try:
                async with self._http.stream(
                    "GET",
                    f"/v1/runs/{run_id}/events",
                    headers={_RELAY_HEADER: user, "last-event-id": str(last)},
                ) as reply:
                    if reply.status_code != 200:
                        return
                    async for line in reply.aiter_lines():
                        if not line.startswith("data:"):
                            continue
                        event = json.loads(line[5:])
                        if not isinstance(event, dict):
                            continue
                        sequence = event.get("sequence")
                        if isinstance(sequence, int):
                            last = max(last, sequence)
                        yield event
                        if event.get("type") == "run_ended":
                            ended = True
            except httpx2.HTTPError, ValueError:
                continue
            if ended:
                return


_MAX_RESUMES = 5


def _object(reply: httpx2.Response) -> dict[str, Any]:
    try:
        body = reply.json()
    except ValueError:
        return {}
    return body if isinstance(body, dict) else {}
