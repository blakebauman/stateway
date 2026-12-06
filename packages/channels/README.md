# stateway-channels

Chat channels for stateway. A channel is a client of the service's HTTP API: it holds no
policy, no decision log and no model credential, and it makes outbound connections only.
[ADR-0012](../../docs/architecture/adr/0012-chat-channel.md) records the design.

The first channel is Slack. A person mentions the app in a channel, or writes to it
directly, and the agent mapped to that place answers in the thread. The run acts for that
person, so the intent's delegation rules apply and each decision record names them.

## Run it

```sh
stateway slack --config channels.toml
```

```toml
[service]
url = "https://stateway.example.internal"
token_env = "STATEWAY_CHANNEL_TOKEN"   # the name of the variable, never the credential

[slack]
app_token_env = "SLACK_APP_TOKEN"      # app-level token, opens the connection
bot_token_env = "SLACK_BOT_TOKEN"
workspace = "T0123ABC"                 # team ID; events from any other are dropped
direct_messages = { agent = "docs-assistant" }   # optional

[slack.channels.C0123ABC]              # channel ID
agent = "docs-assistant"
```

- `service.url` must be `https`. `allow_plain_http = true` permits `http` to a loopback
  address, for a local `stateway dev`.
- The command exits with code 2 when the file is invalid, a variable is unset, or the bot
  token belongs to a different workspace.

In the service's `service.toml`, the channel's credential is a caller that relays users,
limited to the agents it may run:

```toml
[callers."svc:slack"]
agents = ["docs-assistant"]
relays_users = true
```

Leave `tool_content` off for it: the channel posts each call's decision, never its arguments
or result.

## The Slack app

- **Socket Mode** on, with an app-level token that has `connections:write`. The channel
  dials Slack; nothing needs a public address.
- **Bot scopes:** `app_mentions:read`, `chat:write`, `users:read`, `users:read.email`, and
  the history scope of each kind of place it serves (`channels:history`, `groups:history`,
  `im:history`).
- **Event subscriptions:** `app_mention`, and `message.channels`, `message.groups` and
  `message.im` for the places it serves.
- **Interactivity** on, for the buttons. With Socket Mode it needs no request URL.

## What it does

- **Who it answers.** Full members of the configured workspace with a confirmed email
  address. Guests, bots, apps and members of other workspaces get a notice and no run. The
  person's email, in lower case, is the user the service is told.
- **Where.** Only the channels in the file, and direct messages when `direct_messages` is
  set. Everything else is dropped without a reply.
- **Threads.** A mention starts a thread, or joins one. Replies in a thread the channel has
  answered in continue it without a mention until the process restarts; after that, mention
  the app again. The run's history is the thread's earlier text, read from Slack each time:
  what people wrote, and the agent's own answers.
- **Intent.** The channel names no intent; the service's rules choose it. When they can't
  tell, the channel posts a button per candidate. Only the person who asked can choose, and
  the run then starts under that intent. The service still checks it against the agent's
  declared intents and policy.
- **The answer.** The run's text, then one line per tool call: the tool, whether it ran,
  the reason when it was denied, and the decision ID. Model text is posted as plain text,
  so it can't mention people or channels or produce links.
- **Content.** Nothing is written to disk and nothing is logged but identifiers and error
  types. Slack keeps the messages for as long as the workspace's retention says.

A call that needs approval waits for an approver through the service's approval routes;
approving from the thread is not built yet.

## Use it from Python

`SlackChannel(config, api, service)` takes any `SlackApi`, so it can be driven without
Slack. `WebApi` is the implementation over the Slack Web API, and `run_slack` connects it
with Socket Mode.
