# ADR-0006: Typed decisions are an interface, with no dependency on one model

**Status:** proposed, 2026-11-30

## Context

Waehner argues that typed decision models should replace generation for fixed-choice questions
[W][W-JEV][W-RAG]. The evidence is mostly vendor-reported, and in the one independent test
cited, the leading model scored below two LLMs [W-JEV]. That model is hosted-only and
early-access [W-JEV]. stateway has fixed-choice questions too: which permitted intent fits this
request, and which skill applies.

## Options

| Option | For | Against |
|---|---|---|
| Generate with the LLM and parse | No new component. | Untyped. No confidence score. Costly. Hard to evaluate. |
| Depend on a specific hosted decision model | Fast and calibrated, by the vendor's claims. | Lock-in. Vendor-only evidence. Data leaves the perimeter. |
| **A `Decider` protocol** that returns a typed choice, a probability and a model version | Pluggable: rules, a trained classifier, a hosted model, or the LLM with a schema. Evaluated like anything else. | Each backend needs its own calibration check. |

## Decision

Use a typed `Decider[T]` that returns `Choice[T](value, probability, model_version)`.

1. **Choosing the intent at session start.** Confidence bands are part of the policy
   configuration:
   - high: bind the intent;
   - medium or low: *escalate*, or ask the caller.
2. **Decider outputs only enter the PDP context, never the decision itself.** The model
   version is recorded, so replay stays reproducible.
3. **Generation stays for open-ended text.**

## Why the others lost

- **Parsing LLM output:** gives no typing and no calibration.
- **A specific hosted model:** the evidence doesn't justify the lock-in.

## Consequences

Phase 3 ships a rules-based `Decider` for the example (keyword and pattern matching). A
model-backed `Decider` waits for an eval-backed reason to exist.
