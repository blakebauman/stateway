"""Service configuration: a TOML file plus environment variables for secrets."""

import hashlib
import logging
import os
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Literal

from jwt import PyJWKClient, PyJWKSet
from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator, model_validator
from stateway_gateway import ToolCatalog
from stateway_harness import ModelProvider, OpenAICompatibleConfig, OpenAICompatibleProvider
from stateway_policy import (
    ApprovalQueue,
    DecisionLog,
    Enforcer,
    IntentRule,
    ObjectStore,
    PolicyDecisionPoint,
    QueueApprover,
    Revocations,
    SegmentShipper,
    load_bundle,
)
from stateway_runtime import RunLimits, RunManager
from stateway_skills import SkillBundle, SkillError, load_public_key
from stateway_telemetry import JsonlTraceSink, TraceRecorder, TraceSink

from .app import PolicyState, ServiceDependencies
from .identity import IdentityMap, IdentityVerifier, JwtVerifier, StaticTokenVerifier
from .manifest import Release
from .runs import CallerGrant, HostedRuns
from .storage import store_from_url
from .workbench import PACKAGED_ASSETS, Workbench, WorkbenchError

__all__ = [
    "AuthConfig",
    "CallerConfig",
    "ConfigurationError",
    "Destination",
    "ModelConfig",
    "RevokedConfig",
    "RunsConfig",
    "ServiceConfig",
    "ShippingConfig",
    "SkillsConfig",
    "dependencies",
    "load_config",
    "shipping_destinations",
]


_log = logging.getLogger(__name__)


class ConfigurationError(ValueError):
    pass


class SkillsConfig(BaseModel):
    """A skill bundle to serve through ``load_skill``. It must be trusted by a pinned digest,
    a signature from a trusted key, or both; otherwise the service doesn't start."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    bundle: Path
    bundle_digest: str | None = None
    trusted_keys: dict[str, Path] = Field(default_factory=dict)
    """Signing key IDs mapped to Ed25519 public key files (PEM)."""


class RevokedConfig(BaseModel):
    """The kill switch: agents and tools denied before policy. Reloaded on ``SIGHUP``."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agents: tuple[str, ...] = ()
    tools: tuple[str, ...] = ()


class AuthConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("jwks_url")
    @classmethod
    def _https_only(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("https://"):
            raise ValueError("jwks_url must use https://")
        return value

    mode: Literal["jwt", "static"]
    jwks_url: str | None = None
    jwks_file: Path | None = None
    """A JWK set read once at startup, instead of ``jwks_url``: for fixed keys, such as the
    local development stack. Rotating a key then needs a restart."""
    audience: str | None = None
    issuer: str | None = None
    header: str = "authorization"
    subject_claim: str = "sub"
    tenant_claim: str | None = None
    """When set, a token is valid only if this claim equals the deployment's tenant ID."""
    intent_claim: str | None = None
    """When set, the session intent comes from this token claim, and a request that names a
    different intent is denied. Requires ``mode = "jwt"``."""
    jwks_max_stale_seconds: float = Field(default=600, ge=0, le=86_400)
    """How long the last fetched JWK set keeps verifying while ``jwks_url`` is failing, past
    its 300-second refresh. ``0`` rejects every token as soon as a refresh fails."""
    # The name of the environment variable that holds token hashes, not a secret.
    token_hashes_env: str = "STATEWAY_SERVICE_TOKEN_HASHES"  # noqa: S105

    @model_validator(mode="after")
    def _intent_needs_jwt(self) -> AuthConfig:
        if self.intent_claim is not None and self.mode != "jwt":
            raise ValueError('intent_claim needs mode = "jwt": static tokens carry no claims')
        if self.jwks_url is not None and self.jwks_file is not None:
            raise ValueError("Set jwks_url or jwks_file, not both")
        return self


class ShippingConfig(BaseModel):
    """Where decision-log segments go. Credentials come from the environment."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("endpoint_url")
    @classmethod
    def _https_only(cls, value: str | None) -> str | None:
        if value is not None and not value.startswith("https://"):
            raise ValueError("endpoint_url must use https://")
        return value

    destination: str
    endpoint_url: str | None = None
    region: str | None = None
    log_id: str = "default"
    interval_seconds: float = Field(default=30, gt=0)
    max_records: int = Field(default=1000, ge=1, le=100_000)
    retain_local_records: int | None = Field(default=10_000, ge=0)
    """Shipped records to keep in the local log; ``None`` keeps everything."""


class WorkbenchConfig(BaseModel):
    """The workbench (ADR-0011). Without this section ``/workbench`` answers 404."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    assets: Path | None = None
    """A built workbench directory. None uses the one the installed package carries."""


class RunsConfig(BaseModel):
    """Hosted runs (ADR-0009). Without this section the run routes answer 404 and no model
    credential is read."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    max_runs: int = Field(default=20, ge=1, le=10_000)
    """Runs in flight across all callers. Each open event stream also holds a connection, so
    keep ``max_concurrent_requests`` above this."""
    max_runs_per_caller: int = Field(default=5, ge=1, le=10_000)
    """Runs in flight for one caller acting for one user."""
    run_timeout_seconds: float = Field(default=600, gt=0)
    """Longest one run may take, approvals included."""
    event_retention_seconds: float = Field(default=300, ge=0)
    """How long a finished run's events stay readable, in memory."""
    max_buffered_chars: int = Field(default=4_000_000, ge=1024)
    """Content one run may hold in memory for its event stream."""
    max_turns: int = Field(default=8, ge=1, le=64)


class CallerConfig(BaseModel):
    """A verified subject that may start hosted runs."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    agents: tuple[str, ...] = Field(min_length=1)
    """The agents this caller may run."""
    tool_content: bool = False
    """Send tool arguments and results in this caller's run events."""
    relays_users: bool = False
    """This caller is a channel: it states the user each request is for. The service takes
    its word, so its credential is as sensitive as an identity provider's signing key."""


class ModelConfig(BaseModel):
    """Where to reach one model, keyed by the model ID pinned in agent records. The endpoint
    must speak the OpenAI-compatible chat completions API."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    base_url: str
    api_key_env: str | None = None
    """The name of the environment variable that holds the API key. The key itself never
    appears in configuration."""
    timeout_seconds: float = Field(default=120, gt=0)
    allow_plain_http: bool = False
    """Accept an ``http://`` endpoint, for a model server on the same host or private
    network. Prompts and the API key then travel unencrypted."""

    @model_validator(mode="after")
    def _https_unless_allowed(self) -> ModelConfig:
        if not self.base_url.startswith("https://") and not (
            self.allow_plain_http and self.base_url.startswith("http://")
        ):
            raise ValueError("base_url must use https://, or set allow_plain_http")
        return self


class ServiceConfig(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    tenant_id: str = Field(default="default", pattern=r"^[A-Za-z0-9._-]{1,128}$")
    """The one tenant this deployment serves."""
    release: Path | None = None
    """A release directory built by ``stateway build``. It supplies ``policy_bundle``,
    ``catalog``, the skills bundle and ``[allowlists]``, each pinned by the release index, so
    those settings can't be given as well."""
    release_digest: str | None = None
    """Required with ``release``: the SHA-256 of its ``release.json``."""
    intent_rules: dict[str, tuple[IntentRule, ...]] = Field(default_factory=dict)
    """Per agent, the rules that choose a hosted run's intent when the caller names none.
    A release supplies them from the app manifest."""
    policy_bundle: Path
    policy_bundle_digest: str
    catalog: Path
    catalog_digest: str | None = None
    """When set, the catalog file must hash to this ``sha256:`` digest."""
    discovery_interval_seconds: float | None = Field(default=300, gt=0)
    max_request_bytes: int = Field(default=64 * 1024, ge=1024, le=16 * 1024 * 1024)
    """Largest request body accepted on any route, including ``/mcp``."""
    max_concurrent_requests: int = Field(default=100, ge=1, le=10_000)
    """Connections and requests served at once; more get 503. Waiting approvals count."""
    max_calls_per_agent: int | None = Field(default=20, ge=1, le=10_000)
    """Tool calls and decisions one agent may have in flight at once. More are denied and
    recorded as ``too_many_calls``, so one agent can't take every connection. Must not
    exceed ``max_concurrent_requests``; unset it to turn the limit off."""
    tool_timeout_seconds: float = Field(default=120, gt=0)
    """Longest an upstream tool call may run before it becomes an error result."""
    decision_log: Path
    trace_log: Path | None = None
    trace_log_max_bytes: int | None = Field(default=100 * 1024 * 1024, ge=4096)
    """Rotate ``trace_log`` to ``<name>.1`` when it would pass this size. Unset to never
    rotate."""
    host: str = "127.0.0.1"
    port: int = Field(default=8080, ge=1, le=65535)
    allowed_hosts: tuple[str, ...] = ("127.0.0.1:*", "localhost:*")
    allowed_origins: tuple[str, ...] = ()
    approval_timeout_seconds: float = Field(default=300, gt=0)
    approval_retention_days: float | None = Field(default=30, ge=0)
    """Days to keep decided approvals in ``approvals_db``. Their arguments are removed as
    soon as they are decided; the decision itself stays in the decision log. Unset to keep
    them."""
    servers: dict[str, str] = Field(default_factory=dict)
    allowlists: dict[str, tuple[str, ...]] = Field(default_factory=dict)
    identities: dict[str, str] = Field(default_factory=dict)
    approvals_db: Path | None = None
    approvers: dict[str, str] = Field(default_factory=dict)
    viewers: tuple[str, ...] = ()
    """Verified subjects that may read the audit routes: recent decisions and what is
    loaded. Decision records name users and policy inputs, so grant it like audit access."""
    shipping: ShippingConfig | None = None
    revoked: RevokedConfig = RevokedConfig()
    skills: SkillsConfig | None = None
    runs: RunsConfig | None = None
    workbench: WorkbenchConfig | None = None
    callers: dict[str, CallerConfig] = Field(default_factory=dict)
    """Verified subjects that may start hosted runs. Needs ``[runs]``."""
    models: dict[str, ModelConfig] = Field(default_factory=dict)
    """Model endpoints for hosted runs, by model ID. Needs ``[runs]``."""
    auth: AuthConfig

    @model_validator(mode="after")
    def _runs_settings_need_runs(self) -> ServiceConfig:
        if self.runs is None and (self.callers or self.models):
            raise ValueError("callers and models need a [runs] section")
        if self.runs is None and self.workbench is not None:
            raise ValueError("[workbench] needs a [runs] section: the page starts hosted runs")
        return self

    @model_validator(mode="after")
    def _per_agent_limit_fits(self) -> ServiceConfig:
        if (
            self.max_calls_per_agent is not None
            and self.max_calls_per_agent > self.max_concurrent_requests
        ):
            raise ValueError("max_calls_per_agent must not exceed max_concurrent_requests")
        return self


RELOADED = frozenset(
    {
        "policy_bundle",
        "policy_bundle_digest",
        "catalog",
        "catalog_digest",
        "revoked",
        "skills",
        "allowlists",
        "identities",
        "approvers",
        "callers",
        "viewers",
        "release",
        "release_digest",
        "intent_rules",
    }
)
"""Settings a ``SIGHUP`` applies. Any other change needs a restart."""


def load_config(path: Path) -> ServiceConfig:
    """Read TOML. Relative paths resolve against the config file's directory."""
    with path.open("rb") as stream:
        data = tomllib.load(stream)
    base = path.parent
    if "release" in data:
        _expand_release(data, base)
    for key in ("policy_bundle", "catalog", "decision_log", "trace_log", "approvals_db"):
        if key in data and not Path(data[key]).is_absolute():
            data[key] = str(base / data[key])
    skills = data.get("skills")
    if isinstance(skills, dict):
        if "bundle" in skills and not Path(skills["bundle"]).is_absolute():
            skills["bundle"] = str(base / skills["bundle"])
        keys = skills.get("trusted_keys")
        if isinstance(keys, dict):
            for key_id, key_path in keys.items():
                if not Path(key_path).is_absolute():
                    keys[key_id] = str(base / key_path)
    workbench = data.get("workbench")
    if isinstance(workbench, dict) and "assets" in workbench:
        if not Path(workbench["assets"]).is_absolute():
            workbench["assets"] = str(base / workbench["assets"])
    auth = data.get("auth")
    if isinstance(auth, dict) and "jwks_file" in auth and not Path(auth["jwks_file"]).is_absolute():
        auth["jwks_file"] = str(base / auth["jwks_file"])
    return ServiceConfig.model_validate(data)


def _expand_release(data: dict[str, object], base: Path) -> None:
    """Replace ``release`` with the settings it stands for, each pinned by the release index,
    which is itself pinned by ``release_digest``."""
    skills = data.get("skills")
    given = {
        "policy_bundle",
        "policy_bundle_digest",
        "catalog",
        "catalog_digest",
        "allowlists",
        "intent_rules",
    }
    conflicts = sorted(given & data.keys())
    if isinstance(skills, dict):
        conflicts += sorted(f"skills.{key}" for key in {"bundle", "bundle_digest"} & skills.keys())
    if conflicts:
        raise ConfigurationError(f"release already supplies: {', '.join(conflicts)}")
    digest = data.get("release_digest")
    if not isinstance(digest, str) or not isinstance(data["release"], str):
        raise ConfigurationError("release needs release_digest")
    directory = Path(data["release"])
    directory = directory if directory.is_absolute() else base / directory
    try:
        release = Release.load(directory, expected_digest=digest)
    except (OSError, ValueError) as error:
        raise ConfigurationError(f"release: {error}") from None
    data["release"] = str(directory)
    data["policy_bundle"] = str(directory / release.policy_bundle.path)
    data["policy_bundle_digest"] = release.policy_bundle.digest
    data["catalog"] = str(directory / release.catalog.path)
    data["catalog_digest"] = release.catalog.digest
    data["allowlists"] = {agent: list(tools) for agent, tools in release.allowlists.items()}
    data["intent_rules"] = {
        entry.agent: [rule.model_dump() for rule in entry.rules] for entry in release.intent_rules
    }
    if release.skills is not None:
        merged = dict(skills) if isinstance(skills, dict) else {}
        merged["bundle"] = str(directory / release.skills.path)
        merged["bundle_digest"] = release.skills.digest
        data["skills"] = merged


def _static_hashes(variable: str, environ: Mapping[str, str]) -> dict[str, str]:
    """Parse ``sha256hex=subject`` pairs separated by commas. Plain tokens never appear in
    configuration."""
    raw = environ.get(variable, "")
    pairs: dict[str, str] = {}
    for item in filter(None, (part.strip() for part in raw.split(","))):
        digest, _, subject = item.partition("=")
        if len(digest) != 64 or not subject:
            raise ConfigurationError(f"{variable} must contain sha256hex=subject pairs")
        pairs[digest] = subject
    if not pairs:
        raise ConfigurationError(f"Static auth needs token hashes in {variable}")
    return pairs


def _verifier(auth: AuthConfig, environ: Mapping[str, str], tenant_id: str) -> IdentityVerifier:
    if auth.mode == "static":
        _log.warning(
            'auth.mode = "static" accepts long-lived bearer tokens and is meant for local use. '
            'In production, use mode = "jwt" with tokens from an identity-aware proxy.'
        )
        return StaticTokenVerifier(_static_hashes(auth.token_hashes_env, environ))
    if not ((auth.jwks_url or auth.jwks_file) and auth.audience and auth.issuer):
        raise ConfigurationError("JWT auth needs jwks_url or jwks_file, audience and issuer")
    keys: PyJWKClient | PyJWKSet
    if auth.jwks_file is not None:
        keys = PyJWKSet.from_json(auth.jwks_file.read_text(encoding="utf-8"))
    else:
        # The verifier caches the key set for 300 seconds, so a key the identity provider
        # removes stops verifying within that time while its endpoint is reachable.
        keys = PyJWKClient(auth.jwks_url or "", cache_keys=False, cache_jwk_set=False, timeout=5)
    return JwtVerifier(
        keys,
        audience=auth.audience,
        issuer=auth.issuer,
        header=auth.header,
        subject_claim=auth.subject_claim,
        required_claims={auth.tenant_claim: tenant_id} if auth.tenant_claim else None,
        intent_claim=auth.intent_claim,
        refresh_seconds=300,
        max_stale_seconds=auth.jwks_max_stale_seconds,
    )


def dependencies(
    config: ServiceConfig,
    environ: Mapping[str, str] | None = None,
    *,
    config_path: Path | None = None,
) -> ServiceDependencies:
    """Build the service. With ``config_path``, ``SIGHUP`` re-reads that file and applies
    its policy bundle, tool catalog, ``[revoked]`` and ``[skills]`` without a restart."""
    env = os.environ if environ is None else environ
    state = _policy_state(config)
    queue = ApprovalQueue(config.approvals_db) if config.approvals_db is not None else None
    sinks: list[TraceSink] = (
        [JsonlTraceSink(config.trace_log, max_bytes=config.trace_log_max_bytes)]
        if config.trace_log
        else []
    )
    shippers = _shippers(config, env)
    verifier = _verifier(config.auth, env, config.tenant_id)
    skills = _skill_bundle(config.skills) if config.skills is not None else None
    runs = _hosted_runs(config, env)
    # Open the log last: it takes the single-writer lock, which a failed start must not hold.
    log = DecisionLog(config.decision_log)
    return ServiceDependencies(
        enforcer=Enforcer(
            state.pdp,
            log,
            approver=QueueApprover(queue, timeout_seconds=config.approval_timeout_seconds)
            if queue is not None
            else None,
            # The queue approver enforces the deadline itself; this outer bound is a backstop.
            approval_timeout_seconds=config.approval_timeout_seconds + 10,
            revocations=state.revocations,
        ),
        catalog=state.catalog,
        reload=_reloader(config_path, config) if config_path is not None else None,
        max_calls_per_agent=config.max_calls_per_agent,
        tool_timeout_seconds=config.tool_timeout_seconds,
        approval_retention=timedelta(days=config.approval_retention_days)
        if config.approval_retention_days is not None
        else None,
        discovery_interval_seconds=config.discovery_interval_seconds,
        max_request_bytes=config.max_request_bytes,
        require_bound_intent=config.auth.intent_claim is not None,
        skills=skills,
        allowlists={agent: frozenset(tools) for agent, tools in config.allowlists.items()},
        upstreams=dict(config.servers),
        verifier=verifier,
        tenant_id=config.tenant_id,
        identities=IdentityMap(config.identities),
        telemetry=TraceRecorder(sinks),
        decision_log_dir=str(config.decision_log.parent),
        trace_log=config.trace_log,
        allowed_hosts=config.allowed_hosts,
        allowed_origins=config.allowed_origins,
        approvals=queue,
        approvers=dict(config.approvers),
        runs=runs,
        workbench=_workbench(config),
        callers=state.callers,
        viewers=state.viewers or frozenset(),
        intent_rules=state.intent_rules,
        shippers=shippers,
        ship_interval_seconds=config.shipping.interval_seconds if config.shipping else 30,
        retain_local_records=config.shipping.retain_local_records if config.shipping else None,
    )


def _workbench(config: ServiceConfig) -> Workbench | None:
    if config.workbench is None:
        return None
    try:
        return Workbench(config.workbench.assets or PACKAGED_ASSETS)
    except WorkbenchError as error:
        raise ConfigurationError(str(error)) from error


def _hosted_runs(config: ServiceConfig, env: Mapping[str, str]) -> HostedRuns | None:
    if config.runs is None:
        return None
    providers: dict[str, ModelProvider] = {}
    for model, endpoint in config.models.items():
        key: SecretStr | None = None
        if endpoint.api_key_env is not None:
            value = env.get(endpoint.api_key_env)
            if not value:
                raise ConfigurationError(
                    f"Model {model!r} needs its API key in {endpoint.api_key_env}"
                )
            key = SecretStr(value)
        providers[model] = OpenAICompatibleProvider(
            OpenAICompatibleConfig(
                base_url=endpoint.base_url, api_key=key, timeout_seconds=endpoint.timeout_seconds
            )
        )
    limits = RunLimits(
        max_runs=config.runs.max_runs,
        max_runs_per_owner=config.runs.max_runs_per_caller,
        run_timeout_seconds=config.runs.run_timeout_seconds,
        event_retention_seconds=config.runs.event_retention_seconds,
        max_buffered_chars=config.runs.max_buffered_chars,
    )
    return HostedRuns(RunManager(limits), providers, max_turns=config.runs.max_turns)


def _skill_bundle(config: SkillsConfig) -> SkillBundle:
    try:
        keys = {key_id: load_public_key(path) for key_id, path in config.trusted_keys.items()}
        return SkillBundle.load(
            config.bundle, expected_digest=config.bundle_digest, trusted_keys=keys or None
        )
    except (SkillError, OSError, ValueError) as error:
        raise ConfigurationError(f"Skill bundle: {error}") from None


def _policy_state(config: ServiceConfig) -> PolicyState:
    """Everything a reload replaces, validated together so a bad file changes nothing."""
    bundle = load_bundle(config.policy_bundle, expected_digest=config.policy_bundle_digest)
    unknown = set(config.identities.values()) - {a.agent_id for a in bundle.registry.agents}
    if unknown:
        raise ConfigurationError(f"Identities map to unregistered agents: {sorted(unknown)}")
    if overlap := set(config.identities) & set(config.approvers):
        raise ConfigurationError(f"Subjects cannot be both agents and approvers: {sorted(overlap)}")
    if config.approvers and config.approvals_db is None:
        raise ConfigurationError("approvers need approvals_db")
    if overlap := set(config.identities) & set(config.callers):
        raise ConfigurationError(f"Subjects cannot be both agents and callers: {sorted(overlap)}")
    if overlap := set(config.identities) & set(config.viewers):
        raise ConfigurationError(f"Subjects cannot be both agents and viewers: {sorted(overlap)}")
    for agent_id, rules in config.intent_rules.items():
        record = bundle.registry.agent(agent_id)
        declared = {intent.name for intent in record.intents} if record is not None else set()
        if unknown_intents := sorted({rule.intent for rule in rules} - declared):
            raise ConfigurationError(
                f"intent_rules for {agent_id!r} name undeclared intents: {unknown_intents}"
            )
    for subject, caller in config.callers.items():
        for agent_id in caller.agents:
            record = bundle.registry.agent(agent_id)
            if record is None:
                raise ConfigurationError(
                    f"Caller {subject!r} names unregistered agent {agent_id!r}"
                )
            if record.model not in config.models:
                # Checked here so a start or a reload fails, instead of a run failing later.
                raise ConfigurationError(
                    f"Agent {agent_id!r} uses model {record.model!r}, which has no [models] entry"
                )
    return PolicyState(
        pdp=PolicyDecisionPoint(bundle),
        catalog=_load_catalog(config),
        revocations=Revocations(
            agents=frozenset(config.revoked.agents), tools=frozenset(config.revoked.tools)
        ),
        skills=_skill_bundle(config.skills) if config.skills is not None else None,
        allowlists={agent: frozenset(tools) for agent, tools in config.allowlists.items()},
        identities=IdentityMap(config.identities),
        approvers=dict(config.approvers),
        callers={
            subject: CallerGrant(frozenset(caller.agents), caller.tool_content, caller.relays_users)
            for subject, caller in config.callers.items()
        },
        intent_rules=dict(config.intent_rules),
        viewers=frozenset(config.viewers),
    )


def _reloader(path: Path, current: ServiceConfig) -> Callable[[], PolicyState]:
    def reload() -> PolicyState:
        config = load_config(path)
        state = _policy_state(config)
        ignored = sorted(
            name
            for name in ServiceConfig.model_fields
            if name not in RELOADED and getattr(config, name) != getattr(current, name)
        )
        if ignored:
            _log.warning("Restart to apply changes to: %s", ", ".join(ignored))
        return state

    return reload


def _load_catalog(config: ServiceConfig) -> ToolCatalog:
    if config.catalog_digest is not None:
        actual = "sha256:" + hashlib.sha256(config.catalog.read_bytes()).hexdigest()
        if actual != config.catalog_digest:
            raise ConfigurationError("Tool catalog does not match catalog_digest")
    return ToolCatalog.load(config.catalog)


@dataclass(frozen=True, slots=True)
class Destination:
    """Where one copy of the decision log is shipped."""

    name: str
    store: ObjectStore
    prefix: str
    log_id: str


def shipping_destinations(
    config: ServiceConfig, environ: Mapping[str, str] | None = None
) -> tuple[Destination, ...]:
    """The primary destination from configuration and, when ``STATEWAY_DECISION_LOG_REPLICA``
    is set, an independent replica. The replica is off by default."""
    env = os.environ if environ is None else environ
    shipping = config.shipping
    replica = env.get("STATEWAY_DECISION_LOG_REPLICA")
    if shipping is None:
        if replica:
            raise ConfigurationError("STATEWAY_DECISION_LOG_REPLICA needs a [shipping] section")
        return ()
    targets = [("primary", shipping.destination, shipping.endpoint_url, shipping.region)]
    if replica:
        targets.append(
            (
                "replica",
                replica,
                env.get("STATEWAY_DECISION_LOG_REPLICA_ENDPOINT"),
                env.get("STATEWAY_DECISION_LOG_REPLICA_REGION"),
            )
        )
    destinations: list[Destination] = []
    for name, url, endpoint, region in targets:
        try:
            store, prefix = store_from_url(url, endpoint_url=endpoint, region=region)
        except ValueError as error:
            raise ConfigurationError(f"{name} decision-log destination: {error}") from None
        destinations.append(
            Destination(name, store, f"{prefix}/{config.tenant_id}", shipping.log_id)
        )
    return tuple(destinations)


def _shippers(config: ServiceConfig, env: Mapping[str, str]) -> tuple[SegmentShipper, ...]:
    max_records = config.shipping.max_records if config.shipping else 1000
    try:
        return tuple(
            SegmentShipper(
                config.decision_log,
                d.store,
                name=d.name,
                prefix=d.prefix,
                log_id=d.log_id,
                max_records=max_records,
            )
            for d in shipping_destinations(config, env)
        )
    except ValueError as error:
        raise ConfigurationError(f"decision-log shipping: {error}") from None
