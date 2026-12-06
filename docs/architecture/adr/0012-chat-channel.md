# ADR-0012: A first chat channel, in Slack

**Status:** proposed, 2026-12-05

## Context

People reach a stateway app today through the workbench playground or a program that calls
`/v1/runs`. The positioning promises agents where people already work. The first such place
is a chat channel: a person asks an agent in a thread, and an approver decides an escalated
call in the same place.

A chat channel runs into four existing rules:

- **Who the user is.** A hosted run acts for a verified user, taken from the caller's token
  ([ADR-0009](0009-hosted-runs.md), decision 5). A chat platform identifies its own users. It
  doesn't hand the service a token for each of them. ADR-0009 left this open: "Identities for
  surfaces behind IAP, which sends no `act` claim, are decided with the first channel."
- **Who the approver is.** An approval names the person who decided, and the person an agent
  acts for can't approve its call. Both need the approver's own identity, not the channel's.
- **Content.** Prompts and answers must not be stored, traced or recorded by stateway. A
  chat platform keeps every message by design.
- **Network.** The deployment target is one tenant behind an identity-aware proxy
  ([ADR-0008](0008-deployment-target.md)). The proxy rejects requests that carry no identity
  it issued, which includes a chat platform's webhooks.

## Options

**Where the channel runs**

| Option | For | Against |
|---|---|---|
| **A separate process that calls the service's API as a caller** | The chat platform's credentials and its network traffic stay out of the process that holds the decision log. The service gains no chat code. It can be stopped without touching enforcement. | One more process to run. |
| Inside the service | One process. | A chat SDK, its credentials and an always-open outbound connection inside the enforcement process. |

**How it connects to Slack**

| Option | For | Against |
|---|---|---|
| **Socket Mode: the channel opens an outbound WebSocket to Slack** | No public endpoint, so the proxy stays in front of everything. Nothing to verify per request, because the channel dialed Slack itself. | One connection per process; Slack caps concurrent connections per app. |
| Events API over HTTP | Scales across instances. | Needs a public endpoint outside the proxy, with request-signature checks. |

**How the service learns the user**

| Option | For | Against |
|---|---|---|
| **A caller the operator marks as a channel may state the user it relays for** | Works with any identity provider, including a proxy that issues no delegated tokens. The trust is explicit, per caller, and off by default. | The service trusts that caller's mapping from chat user to user. A compromised channel can name any user. |
| Delegated tokens (`act` claim) minted for each chat user | The service verifies every user itself. | Needs a token service that will mint a token for an arbitrary user on a chat adapter's word. That moves the same trust into a second system that doesn't exist yet. |
| Runs act for the channel itself | No new trust. | Every decision record names the channel instead of the person, delegation rules can't apply, and self-approval can't be checked. |

## Decision

1. **A new package, `stateway-channels`, holds the Slack channel, started with
   `stateway slack`.** It depends on no other workspace package: it is a client of the
   service's HTTP API and holds no policy, no log and no model credential.
2. **It connects with Socket Mode.** It needs a Slack app-level token and a bot token, named
   by environment variable, and makes outbound connections only: to Slack and to the service.
3. **Channel callers may state the user.** `[callers.<subject>]` gains `relays_users = true`.
   Such a caller sends the user in a `stateway-on-behalf-of` header on run and approval
   requests. The service treats it as the verified user for delegation rules, decision
   records and the self-approval check. Any other caller that sends the header is refused.
   - The user is the person's email address as Slack reports it for a workspace member.
     Guests, bots, and members with no confirmed email are refused.
   - The operator lists the Slack workspace the channel may serve. Events from any other
     workspace are dropped.
4. **A channel maps chat places to agents in its own configuration.** A `channels.toml`
   beside `service.toml` names, for each Slack channel ID, the agent that answers there. The
   service's `[callers]` grant still limits which agents the channel may run at all. The app
   manifest is unchanged: where an agent is reachable is deployment configuration, like
   `[callers]` and `[models]`.
5. **A conversation is a thread.** A mention of the app, or a direct message, starts a run.
   Replies in the thread continue it; the channel sends the earlier user and assistant text
   of that thread as the run's history, read from Slack each time. The channel keeps no
   conversation of its own.
6. **Intent selection is unchanged.** The channel sends no intent. When the service answers
   `intent_unconfirmed`, the channel posts the candidates as buttons and starts the run under
   the one the person picks. `intent_refused` is posted as a plain refusal.
7. **Answers show their decisions.** The channel posts the run's text, and under it one line
   per tool call with the tool, the outcome and the decision ID. It never posts tool
   arguments or results: it is not granted `tool_content`.
8. **Approvals happen in the thread.** When a call escalates, the channel posts the tool, the
   intent, the reasons and the declared policy inputs, with Approve and Deny buttons that ask
   for a reason. The click is relayed to `/v1/approvals` with the clicking person as the
   stated user. The service checks that this user is an approver and is not the person the
   run acts for. For this, an approver's subject in `[approvers]` may be an email address,
   and a relaying caller may use the approval routes on a stated approver's behalf.
9. **stateway still stores no content.** The channel holds a run's text in memory until it is
   posted and writes nothing to disk. Slack's own retention is the workspace's setting, and
   `SECURITY.md` says so.
10. **It is built in this order:** the relayed-user rule in the service; mentions, threads and
    answers; intent choice; approvals in the thread.

## Why the others lost

- **Inside the service:** the enforcement process should hold as few credentials and open as
  few connections as it can. A separate caller also proves the API is enough for a channel.
- **Events API:** it needs an endpoint the proxy doesn't guard. Revisit it when one
  deployment needs more than one channel process.
- **Delegated tokens:** they are the better end state. They need a token service that
  doesn't exist, and that service would have to trust the channel in the same way.
- **Acting for the channel:** it throws away the user, which delegation, audit and approval
  all depend on.

## Consequences

- `SECURITY.md` gains the channel trust: a caller with `relays_users` can name any user, so
  its credential is as sensitive as an identity provider's signing key. It also gains
  Slack's retention of content and the workspace allowlist.
- `on_behalf_of` in a decision record can now come from a relaying caller. The record
  doesn't say which path set it; the caller's subject is in the run's trace. If that proves
  too weak for audit, the decision record format gains a field in a later version.
- The workspace gains `slack-sdk` as a locked dependency of `stateway-channels` only. The
  service image doesn't need it unless the channel runs from the same image.
- `stateway dev` can start the channel when Slack tokens are present, so an app can be tried
  in a test workspace.
- A second chat platform is a second module in `stateway-channels` with the same rules:
  outbound connection, stated user from a verified workspace identity, no stored content.
