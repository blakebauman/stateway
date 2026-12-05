# ADR-0010: An app is a manifest in Git, built into a pinned release

**Status:** proposed, 2026-12-05

## Context

What makes up one deployable set of agents is spread over several places:
- `registry.toml` holds the agents, intents, tools and constraints;
- a directory holds the skills, and their tiers and approvers are arguments to `promote`;
- the tool catalog is built by connecting to the upstream servers and enabling tools in code;
- `service.toml` repeats the server names, the allowlists and three digests.

The only thing that assembles them is `tools/local_service.py`, which is written for the
governed docs example. A new agent means copying that script. Nothing names the whole, so
nothing can validate it, build it or run it with one command.

The existing rules still apply: sources live in Git and the runtime loads only artifacts
pinned by digest ([ADR-0003](0003-skill-registry-storage.md)), tools start disabled and a
changed description needs approval, and people declare intents
([ADR-0005](0005-code-versus-llm.md)).

## Options

| Option | For | Against |
|---|---|---|
| **A manifest (`stateway.toml`) that refers to the registry and skills, plus a build that writes a pinned release** | The registry format and the bundle formats don't change. One file names the app. Review happens in Git. | One more file and a build step. |
| Put everything in `registry.toml` | One file. | Mixes the policy source with server names and skill promotion, and changes a format that compiles into the policy bundle. |
| Define apps in Python | Flexible. | Not reviewable as data, and validating it means running it. |
| Let the service read the manifest directly | No build. | The runtime would load unpinned sources, which ADR-0003 rejected. |

## Decision

1. **`stateway.toml` is the app manifest, format `stateway.app.v1`.** It holds:
   - the app's name and version;
   - the path to the registry and to the skills directory;
   - each skill's tier, approvers and, where the tier needs it, its eval evidence file;
   - the name of each upstream MCP server and the tools taken from it;
   - the intent rules for the rule-based decider, where the app uses one;
   - a `[dev]` table with local server addresses and model endpoints.

   Unknown keys are refused, so a manifest written for a later version fails instead of being
   half read.
2. **The manifest describes the app; `service.toml` describes the deployment.** Addresses,
   subjects, credentials, storage, auth and limits stay in `service.toml` and are owned by the
   operator. Outside `[dev]`, a manifest holds no address and no secret.
3. **Tool approval is a lock file in Git.** `stateway.lock` records, for each enabled tool,
   its server, owner and the digest of its approved description. Changing it is a reviewed
   change, and that review is the approval. A build fails when an enabled tool is missing
   or its upstream description no longer matches the lock, so a release never quietly lacks
   a tool. At runtime the service already hides a tool whose description changed.
4. **`stateway build` writes a release directory:** the policy bundle, the tool catalog, the
   skills bundle and `release.json`, which lists each artifact's digest, the agents'
   allowlists and the intent rules. `service.toml` can name a `release` directory and its
   `release_digest` in place of the separate bundle, catalog, skills and allowlist
   settings. Skill promotion dates come from the manifest, so the same sources and the same
   upstream descriptions build the same release. The service loads a release exactly as it
   loads those artifacts today, by pinned digest.
5. **Four commands:**
   - `stateway init` writes a starting manifest, registry and skill.
   - `stateway check` validates the manifest, the registry, the skills and the lock without
     the network.
   - `stateway build` connects to the servers, checks descriptions against the lock and
     writes the release. `--update-lock` rewrites the lock for review.
   - `stateway dev` builds, writes a local `service.toml` with local keys and hosted runs on
     ([ADR-0009](0009-hosted-runs.md)), and starts the service.
6. **One release per deployment.** A deployment already serves one tenant with one bundle and
   one catalog. An organization with several apps lists them in one registry or runs one
   deployment each.
7. **The manifest model, the build and the commands live in `stateway-service`**, which owns
   the `stateway` command and the configuration a release feeds. `stateway.app.v1` and the
   release index get schemas and `formats.md` entries there.

## Why the others lost

- **Everything in the registry:** the registry is the policy source, and its content
  determines the bundle digest. Server names and promotion records don't belong in it.
- **Apps in Python:** an enterprise reviewer needs to read what an app may do without running
  code.
- **Reading the manifest at runtime:** it gives up the proof of what ran.

## Consequences

- `tools/local_service.py` shrinks to key generation, signing and a call to the build. `make serve`
  and `make agent` keep working, and the example gains a `stateway.toml` and a
  `stateway.lock`.
- The build doesn't sign. Signing a skills bundle stays a separate step with the operator's
  key, as it is now.
- Later phases add tables to the manifest (channels, knowledge sources). Each is an optional
  addition to `stateway.app.v1` with its own ADR.
- Signing a whole release, so one signature covers policy, catalog and skills, becomes
  possible because `release.json` is a single digest target. It isn't part of this decision.
