# ADR-0001: The policy engine is Cedar, evaluated in-process

**Status:** proposed, 2026-11-30

## Context

The decision point (PDP) must be deterministic, explainable to an auditor, cheap enough to run
inline on every tool call, and able to show *which* policy decided an outcome. Uber's decision
point (AI Guard) runs small ML models [U-SEC], and the user chose a deterministic engine
instead. The policy model has three parts:
- an agent is the **principal**;
- a tool is the **action**;
- the tool's declared inputs are the **resource**.

The **context** carries the session intent, the risk tier, and any decision-model outputs,
each with its version.

## Options

| Option | For | Against |
|---|---|---|
| **Cedar via `cedarpy`, in-process** | A policy language built for authorization. *Forbid* overrides *permit*, and the default is deny. Responses name the policies that decided them. Supports a schema to validate against at provisioning time. The binding wraps the Rust implementation and ships cp314 wheels, an Apache-2.0 licence and a CycloneDX SBOM (checked in the 4.12.2 wheel). | It's a community binding, and PyPI metadata lists no source repository, which is a supply-chain risk. Cedar has only permit and forbid, so *escalate* must be modelled separately. |
| OPA/Rego as a sidecar | Mature, widely deployed. | A separate process and an HTTP hop on every tool call, which introduces a new place to fail open or closed. Rego is a general-purpose language, which makes policies harder to review. The Python client is HTTP-only (`opa-python-client` 3.0.0). |
| Our own Python evaluator | No dependencies, and decision explanations match our model exactly. | We would own the language's semantics, its analysis and its correctness. Auditors couldn't reuse any existing knowledge or tooling. |
| Classifier or LLM as the decision point (Uber's approach) | Can judge meaning. | Not deterministic, so replay is only as reliable as model pinning. The user rejected it. |

## Decision

Use Cedar through `cedarpy`, called in-process, behind a `PolicyEngine` protocol.

**Escalation** is a second, deterministic policy set:
1. The main set decides first. If it denies, the outcome is *deny*.
2. If it allows, the *approval* set is evaluated. Any matching permit there means *escalate*.

Shadow mode evaluates a candidate bundle next to the enforced one and records the outcome with
`mode=shadow`. Shadow results never affect the call.

## Why the others lost

- **OPA:** a network hop in the hot path, and a weaker fit for agent, tool and resource
  authorization.
- **Our own evaluator:** policy semantics we would have to defend alone.
- **ML as the decision point:** rejected outright. Classifiers may only feed version-pinned
  values into the context ([ADR-0006](0006-typed-decisions.md)).

## Consequences

- Pin `cedarpy` exactly. Keep the `PolicyEngine` protocol narrow so that an OPA or Rust-binding
  adapter can replace it.
- Phase 3 starts with a spike to confirm the binding's API for evaluation, schema validation
  and diagnostics. If schema validation isn't exposed, compile-time checks move into
  `stateway-policy`.
- Resolved 2026-11-30: the binding's maintainer and source are confirmed (below), and CI verifies
  the provenance of every locked wheel.

## Binding provenance

Checked on 2026-11-30 for `cedarpy` 4.12.2:

- **Source:** [k9securityio/cedar-py](https://github.com/k9securityio/cedar-py), owned by the
  k9 Security organization, Apache-2.0, maintained since 2023. Most commits and every recent
  release come from one maintainer. The Cedar project's own list,
  [cedar-awesome](https://github.com/cedar-policy/cedar-awesome), names it as the Python
  binding. The Cedar organization publishes a Go implementation and a Java binding, but nothing
for Python.
- **What it wraps:** the wheel's CycloneDX SBOM lists the official `cedar-policy`,
  `cedar-policy-core` and `cedar-policy-formatter` crates, version 4.12.0.
- **Build provenance:** every wheel pinned in `uv.lock` has a Sigstore build attestation from
  that repository's `CI.yml`, built from tag `v4.12.2`. The project publishes to PyPI through
  trusted publishing. PyPI shows no attestations for these files because the upload tool
  doesn't send them; they are held on GitHub. `make provenance` checks them in CI, including
  after each Dependabot update.
- **Gaps:** PyPI metadata names no maintainer, licence or repository. The binding trails Cedar
  releases (4.12.0 against upstream 4.15.0 on this date). It depends on one main maintainer.

**When to revisit:** if releases stop tracking Cedar, in particular a security fix, or the
maintainer becomes inactive. The fallbacks, in order of preference:

1. Cedar's official WebAssembly build (`@cedar-policy/cedar-wasm`), run through a WASM runtime.
   It's the same engine with no Rust toolchain, but needs Python glue code.
2. A stateway-owned binding over the `cedar-policy` crate, built with maturin.
3. A pure-Python evaluator for the subset of Cedar that `compile_bundle` generates, checked
   against the Rust engine and Cedar's integration tests. This weakens the claim that policies
   run on Cedar itself.

Each one is a new `PolicyEngine` implementation, so the rest of stateway doesn't change.
