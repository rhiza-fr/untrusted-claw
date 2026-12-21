# Securing a claw

A claw is an OpenClaw agent that runs on its own. This page lists what is unsafe or awkward by
default in OpenClaw and OpenShell, what this repo does about it, and what stays open. How the
parts fit together is in [architecture.md](architecture.md).

It applies to OpenClaw 2026.12.14 and OpenShell v0.1.12. Defaults marked [docs] come from the
vendor documentation. Points marked (inferred) follow from the configuration and have not been
tested.

## The problem

An agent becomes dangerous when it combines private data or credentials, untrusted content, and
a way to send data out. A repo maintainer has all three: it holds a git token, reads and runs
repo code, and pushes.

Prompt injection cannot be prevented reliably, so the design accepts that the model will
sometimes follow hostile instructions, and limits what that can do. Instructions in `AGENTS.md`
help, but they are not a boundary.

## OpenClaw

### Install gotchas

- **State must stay together.** The plugin install creates client credentials next to the state
  database. If only part of `~/.openclaw` is persisted, the two no longer match and the gateway
  does not start. The whole directory is one volume.
- **An invalid config crash-loops the gateway.** For example, `prune.idleHours` must be a whole
  number. Validate it first ([operations.md](operations.md#update)).
- **Single-file bind mounts go stale.** `git pull` replaces `AGENTS.md`, but the container keeps
  the old file until it is restarted.
- **The plugin rejects a group-writable policy file.** `entrypoint.sh` copies the mounted policy
  to a private 0600 file.
- **Mount points must exist as `node`.** Otherwise Docker creates them as root and the
  `openshell` CLI cannot write its config.
- **Node tunnels plain HTTP through CONNECT.** Squid has to allow the model's address before its
  rule that limits CONNECT to port 443.
- **`NO_PROXY` needs localhost.** Otherwise the healthcheck goes through the proxy.
- **`skipBootstrap` also skips the persona files of `main`.** The entrypoint seeds them once.
- **`openclaw agent` can return before the session ends.** Check what was pushed, not what the
  command returned.

### Defaults and what we do

| Default or risk | Addressed by |
|---|---|
| Sandboxing is off [docs] | `sandbox.mode: "all"`, backend `openshell` |
| Sandbox scope is per agent, so tasks would share one [docs] | `scope: "session"`; idle task sandboxes are pruned after 1 hour |
| Elevated exec runs outside the sandbox [docs] | `tools.elevated.enabled: false` |
| Some tools run in the gateway container, not the sandbox: browser, web, GitHub, cron, gateway control | All denied to models; the `-browser` image is not used; only the operator declares timers |
| `autoProviders` is on [docs] | Off, and `providers` is empty. The orchestrator attaches one repo's token to each task sandbox |
| In a container, the gateway binds to all interfaces [docs] | Internal Docker network, token auth, published on the host's loopback only |
| Plugins run inside the gateway process as trusted code [docs] | Only the OpenShell plugin is added. The container has no capabilities, `no-new-privileges`, no Docker socket and a non-root user |
| The OpenClaw process has open egress | Internal network; its own Squid port reaches only the model's address, and requests are logged |
| Its gateway certificate counts as an administrator | The interceptor limits it to the approved sandboxes |
| Memory lets one injection persist into later sessions | Repo work goes to a `task` agent with no memory and no workspace access; `main` is told to check PRs by metadata only |
| An agent can rewrite its own instructions | `AGENTS.md`, the config and the policies are mounted read-only |

### Still open

- **Commands in existing sandboxes.** The interceptor cannot see streaming calls, so a compromised
  OpenClaw process can run commands in any sandbox, including those of the orchestrator's jobs. It
  could influence their results and what lands on `claw/maintenance`. No sandbox holds the `claw`
  user token, and a person merges.
- **The memory of `main`.** Entries have no source label and do not expire, and `main` reads task
  reports, which are untrusted. A misled `main` could change its own memory (inferred). It has no
  Git credentials.
- The OpenClaw image and plugin are pinned by version, not by digest.
- The container's root filesystem is not read-only.

## OpenShell

### Install gotchas

**Gateway**

- **v0.1.13 does not ship the Docker driver.** v0.1.12 is the last release that has it.
- **TLS needs explicit wiring.** The gateway does not start without its certificate, and the
  Docker driver needs `guest_tls_ca` and `driver_dir`.
- **The gateway listens on loopback only.** `gateway-relay` and `ingress` carry mTLS through to
  OpenClaw under a hostname that is in the certificate (`openshell`).
- **`host.openshell.internal` maps to 127.0.0.1**, not to docker0. Services for sandboxes must be
  published on loopback.
- **Docker does not publish ports of internal-only containers**, hence `ingress`.

**Sandbox image**

- **The working directory must belong to the sandbox user** (uid 1000), or creation fails with
  `WorkspaceValidationFailed`.
- **The exec shell does not get the image's `ENV`.** Put uv and pip settings in `/etc`.
- **The plugin's file tools need a plain `python3`** on the path.
- **Multiprocessing needs `/dev/shm`** listed as writable in the policy.

**Use**

- **Sandboxes are reused within a session**, and keep the image and policy they were created with.
  Delete them after changing either.
- **Sandbox names are limited to 19 characters.**
- **The proxy drops URL paths that contain `%2F`**, unless the provider profile sets
  `allow_encoded_slash: true`. This matters for API calls on branches with a slash in the name.
- **Two rules for the same host must have matching settings**, or the gateway rejects profile
  updates. The task policy leaves Gitea to the provider for this reason.
- **`profile lint` does not reject unknown fields**, so a clean lint does not prove that a setting
  exists.
- **`sandbox download` only reads below `/sandbox`.** Use `cat` for other paths.
- **A sandbox's log is deleted with the sandbox.** Stream it if you want to keep it.

### Defaults and what we do

| Default or risk | Addressed by |
|---|---|
| Endpoint rules default to `audit`: violations are logged but allowed [docs] | `enforcement: enforce` on every endpoint |
| Without `protocol`, any method and path is allowed [docs] | `protocol: rest` on every endpoint |
| An attached provider adds its own rules to the policy [docs], so a "clone only" sandbox can end up able to push | Separate `gitea-lan-ro` profile with clone-only rules, and a read-only deploy token per repo. The orchestrator compares the live policy with the file before it uses a sandbox |
| A hostname can resolve to another address | `allowed_ips` pins the git and model endpoints |
| AppArmor is `Unconfined` for the Docker driver | `app_armor_profile = "RuntimeDefault"` |
| Disabling TLS also removes client authentication | TLS stays on, with mTLS |
| Installer and binaries come from the network | Pinned version and SHA-256 sums; no upstream install script |
| Telemetry | `OPENSHELL_TELEMETRY_ENABLED=false` |

### Still open

- **Landlock is best effort by default.** If the filesystem rules cannot be applied, the sandbox runs
  without them and logs a finding [docs]. The policies here do not set `hard_requirement`. Network
  rules and Docker's own isolation do not depend on it.
- **The gateway user is in the `docker` group**, which is equivalent to root on the host. The
  systemd unit is hardened, but whoever controls the gateway controls the host.
- **The gateway is held at v0.1.12**, so it also misses later security fixes.
- The sandbox image is pinned by a tag made from its image id, not by a registry digest.
- With Gitea over plain HTTP, the real token crosses the network unencrypted after the OpenShell
  proxy inserts it.

## The two together

### Least privilege per job

The orchestrator (`orchestrator/claw_maint.py`) is a script, not a model. It splits the work so
that each job gets only the access it needs:

| Sandbox | Runs repo code | Git | Network besides git |
|---|---|---|---|
| `audit` | No, reads the lock file | Read | devpi, PyPI JSON, OSV |
| `test` | Yes | Read | devpi |
| `relock` | No | None | PyPI JSON |
| `fix` | Only what `uv lock` may build | Read | devpi |
| `task` (model) | Yes | Write, one repo | devpi, model |

It runs in its own container, the only one that holds the `claw` Gitea token. It pushes from a bare
clone and never runs repo code.

### Accepting agent work

- Tasks push to throwaway `claw/task-*` branches. The orchestrator checks each one in a fresh
  clone and fast-forwards only work that passes.
- Work is rejected if it touches `uv.lock`, CI files or files its cq item does not name, adds a
  test failure, drops a test, raises ruff findings, lowers the cq score beyond a small tolerance
  or does not fix its item.
- The last verified head is stored outside the sandboxes. Commits pushed to the maintenance branch
  by anything else are dropped.

### Limiting Gitea

- `claw` is a separate account that reaches only repos it owns or collaborates on.
- On a target repo, only the owner can push to `main` or merge, and only `claw` can push to
  `claw/maintenance`.
- Sandboxes hold deploy tokens: one repo, git only, no API.
- Actions is disabled on the repos claw can write to. Otherwise a pushed workflow could run on a
  runner with internet access.

### Still open

- **devpi is a narrow way out.** It fetches from PyPI on request, so data can be encoded in package
  names. The [demo](../demo/README.md) shows it.
- **A `task` sandbox combines untrusted code with a write token.** The code cannot read the token,
  but it can push to the target repo, the only one it reaches.
- **Only `main` and `claw/maintenance` are protected.** A task could overwrite or delete other
  branches and tags of its repo (inferred).
- **The gate trusts output from a sandbox that runs repo code.** Hostile code could forge its result
  (inferred). Treat `claw/gate` as a quality signal, not as proof that a change is safe.
- **`uv lock` can run a package's build code in the `fix` sandbox.** It cannot push, but it can
  change the commits that the orchestrator pushes to `claw/maintenance`.

## Coverage against MITRE ATLAS

[MITRE ATLAS](https://atlas.mitre.org/) catalogues attacks on AI systems. The techniques below are
those of MITRE's OpenClaw investigation (see Sources). The status is our own assessment of the
configuration. "Contained" means that the attack can still succeed against the model, but the
layers around it limit the damage.

| Technique | Status | Covered by | Not covered |
|---|---|---|---|
| Prompt injection, prompt smuggling, drive-by compromise, malicious link | Contained | Web and browser tools denied; egress denied by default | Repo content still reaches the model |
| Supply chain: AI software | Mostly | No third-party skills are configured, and OpenClaw reaches only the model; OpenShell is checksummed | OpenClaw image and plugin have no digest |
| Supply chain: model | Open | The operator chooses the model endpoint | No check of the model's origin or hash |
| Context poisoning: memory, thread | `task` yes, `main` partly | `task` has no memory and a new sandbox per session | `main`'s memory has no source labels or expiry |
| Escape to host | Mostly | Landlock, seccomp, AppArmor, non-root | Landlock is `best_effort`; the gateway user is in the `docker` group |
| Modify AI agent configuration | Yes | Config, instructions and policies are mounted read-only; the interceptor denies other policies | |
| Credential harvesting, credentials from agent configuration | Mostly | Sandboxes see placeholders; one deploy token per repo | A task can use its token; OpenClaw's process holds its client certificate and gateway token |
| Data from AI services | Mostly | A task reaches one repo, devpi and the model | |
| Exfiltration via agent tools | Partly | Egress denied by default, messaging denied to `task` | Data in package names, through devpi |
| Data destruction via agent tools | Mostly | Disposable task sandboxes; two protected branches | Other branches and tags; `main`'s own workspace |

Of the mitigations that ATLAS recommends, there is no filter on what the model reads or writes,
nobody approves single tool calls, and there are no alerts. The sandbox policy, the checks and the
review of the pull request take their place.

## Sources

- MITRE: [ATLAS OpenClaw investigation](https://www.mitre.org/sites/default/files/2026-02/PR-26-00176-1-MITRE-ATLAS-OpenClaw-Investigation.pdf) (PDF)
- OpenClaw: [sandboxing](https://docs.openclaw.ai/gateway/sandboxing),
  [sandbox config](https://docs.openclaw.ai/gateway/config-agents/sandbox),
  [OpenShell plugin](https://docs.openclaw.ai/gateway/openshell),
  [tool permissions](https://docs.openclaw.ai/gateway/security/tool-permissions),
  [network exposure](https://docs.openclaw.ai/gateway/security/network-exposure),
  [prompt injection](https://docs.openclaw.ai/gateway/security/prompt-injection)
- OpenShell: [policy overview](https://docs.nvidia.com/openshell/latest/how-it-works/policies/overview),
  [policy schema](https://docs.nvidia.com/openshell/latest/how-it-works/policies/schema),
  [network rules](https://docs.nvidia.com/openshell/latest/how-it-works/policies/network-rules),
  [default policy](https://docs.nvidia.com/openshell/latest/how-it-works/policies/default-policy)
