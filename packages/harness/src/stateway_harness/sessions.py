"""Open a session by choosing its intent from the request (ADR-0006)."""

import uuid
from dataclasses import dataclass

from stateway_policy import AgentRecord, Decider, IntentBands, IntentSelection, select_intent
from stateway_telemetry import IntentSelected, TraceRecorder

from .agent import Session

__all__ = ["SessionOpening", "open_session"]


@dataclass(frozen=True, slots=True)
class SessionOpening:
    """``session`` is set only when the intent was bound. On ``escalate`` the caller should
    confirm the intent with the user or an approver; on ``refuse`` no permitted intent fits."""

    selection: IntentSelection
    session: Session | None


async def open_session(
    agent: AgentRecord,
    request: str,
    decider: Decider[str],
    *,
    telemetry: TraceRecorder,
    bands: IntentBands | None = None,
    run_id: str | None = None,
    tenant_id: str = "default",
) -> SessionOpening:
    selection = await select_intent(agent, request, decider, bands or IntentBands())
    run = run_id or f"run_{uuid.uuid4().hex}"
    telemetry.emit(
        IntentSelected(
            run_id=run,
            tenant_id=tenant_id,
            agent_id=agent.agent_id,
            outcome=selection.outcome,
            intent=selection.intent,
            probability=round(selection.choice.probability, 6),
            decider_version=selection.choice.decider_version[:128],
        )
    )
    session = None
    if selection.outcome == "bind" and selection.intent is not None:
        session = Session(intent=selection.intent, run_id=run, tenant_id=tenant_id)
    return SessionOpening(selection=selection, session=session)
