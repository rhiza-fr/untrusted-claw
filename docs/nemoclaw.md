# Compared with NemoClaw

[NemoClaw](https://github.com/NVIDIA/NemoClaw) is NVIDIA's reference stack for running agents such
as OpenClaw in OpenShell. It calls itself early-preview alpha. This comparison comes from reading
the source of both generations, not from running them:

- **v0** (v0.0.149): the original OpenClaw stack, with OpenShell 0.0.116 in its blueprint.
- **v1** (v0.1.1): a Rust rewrite that deploys from one declarative config and supports several
  agents. It pins OpenShell 0.1.12, as this repo does, and OpenClaw 2026.11.13.

## The main difference

NemoClaw runs OpenClaw itself inside the sandbox, one sandbox per agent. We run OpenClaw
in a Docker container and give each task session its own sandbox.

| | NemoClaw | This repo |
|---|---|---|
| A compromised OpenClaw process | Held by the sandbox policy; OpenShell keeps the provider keys | Held by Docker and Squid, but has the OpenShell client certificate |
| Two tasks of the same agent | Share files and credentials | Separate sandboxes |
| OpenClaw's gateway token | Readable inside the sandbox (v0) | Not passed to task sandboxes |
| Agent instructions and config | Writable by the agent (v0); the advice is to recreate the sandbox after a compromise | Mounted read-only |
| Who accepts the agent's work | Out of scope | Orchestrator, then a person |

NemoClaw protects better against a compromised agent process. Our layout protects better
against one hostile repo affecting the next. Repo code is our main threat, so we keep
our layout.

## What it does by default

- **Network:** v1's default preset allows only the declared inference and search
  endpoints. v0 also allows ClawHub, openclaw.ai and the npm registry. GitHub and
  messaging were removed from v0's baseline and are now opt-in.
- **Rules:** v0's endpoints use `protocol: rest`, `enforcement: enforce` and a list of
  allowed binaries, as ours do.
- **Landlock:** `best_effort` in both. A TODO in v0's policy says that enforcing it
  "can break things in unpredictable ways".
- **Images:** v1 requires a SHA-256 digest for every sandbox image.
- **Blocked requests (v0):** an operator can approve them live in `openshell term`.
- **Telemetry (v1):** on by default, without asking. `NEMOCLAW_DISABLE_TELEMETRY=1` turns it off.

In both layouts, an agent that reads untrusted content while it holds a write credential can misuse
that credential at any allowed destination.

## Sources

- [v1 threat model](https://github.com/NVIDIA/NemoClaw/blob/v0.1.1/docs/security/threat-model.md)
- [v1 sandbox policy](https://github.com/NVIDIA/NemoClaw/blob/v0.1.1/docs/security/sandbox-network.md)
- [v0 filesystem controls](https://github.com/NVIDIA/NemoClaw/blob/v0.0.149/docs/security/filesystem-controls.mdx)
