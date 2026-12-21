# Architecture

What runs where, who talks to whom, and what each boundary is for. The risks behind these
choices are in [securing-a-claw.md](securing-a-claw.md).

```mermaid
flowchart TB
  subgraph host["Host (systemd)"]
    timer["claw-maint.timer"]
    gw["openshell-gateway<br/>mTLS, loopback"]
    int["claw-interceptor<br/>approves every write"]
  end
  subgraph compose["Docker Compose"]
    orch["orchestrator<br/>one-shot, holds the Gitea token"]
    oc["openclaw<br/>runs the agents"]
    proxy["proxy (Squid)"]
    devpi["devpi"]
  end
  subgraph sandboxes["OpenShell sandboxes"]
    task["oc-*: agent tasks"]
    jobs["m-*: audit, test, fix, relock"]
  end
  model["model endpoint"]
  gitea["Gitea"]
  internet["PyPI, OSV"]
  timer --> orch
  orch -->|starts tasks| oc
  oc -->|mTLS| gw
  orch -->|mTLS| gw
  gw <--> int
  gw -->|creates| task
  gw -->|creates| jobs
  oc --> proxy
  orch --> proxy
  devpi --> proxy
  proxy -->|for OpenClaw| model
  proxy -->|for the orchestrator| gitea
  proxy -->|for the caches| internet
  task --> devpi
  task --> model
  task -->|read and write, one repo| gitea
  jobs --> devpi
  jobs -->|clone only| gitea
  jobs -->|audit and relock only| internet
```

## Three layers

1. **Host**: the OpenShell gateway and its interceptor, installed by `openshell/install.sh` as
   systemd services. The gateway drives the Docker daemon to create sandboxes, so it is host
   infrastructure like Docker itself.
2. **Docker Compose**: OpenClaw, the orchestrator, the egress proxy and the supporting
   services. Gitea and the model server are not part of it: claw uses
   existing ones.
3. **OpenShell sandboxes**: one per task session or job. All git, test, build and install
   commands that touch a repo's files run there, never in the OpenClaw container. The
   orchestrator only pushes, from a bare clone.

OpenClaw does not itself run inside a sandbox. A sandbox cannot reach the gateway, so a
sandboxed OpenClaw could not create sandboxes per task, and all tasks would share one.
Isolation per task matters more here: target repos run untrusted code, and one repo's tests
must not reach another repo's files or credentials.

## What OpenShell adds to Docker

A container either reaches a network or it does not. OpenShell adds, per sandbox:

- **Filesystem and process limits**: Landlock and seccomp, non-root, no capabilities. Changing
  them needs a new sandbox.
- **Egress policy**: denied by default. Rules match host, port, address and calling binary,
  and with `protocol: rest` also method and path.
- **Credential substitution**: the sandbox sees only a placeholder. The real secret is
  inserted on the way out, for the bound host, port and path only.
- **No path to the gateway**: a task cannot create sandboxes or change its own policy.

Policies are YAML files in `openshell/policies`. Credential profiles are in
`openshell/profiles`; the rules of an attached provider are added to the sandbox's policy.

## Networks

| Network | Internal | Members | Way out |
|---|---|---|---|
| `claw` | yes | openclaw, orchestrator, proxy, ingress and the optional services | Squid |
| `maint` | yes | orchestrator, proxy | Squid, to Gitea on port 80 only |
| `egress` | no | proxy | the allowlists in `proxy/` |
| `ingress` | no | ingress | publishes services on the host's loopback |

- OpenClaw uses its own Squid port, which reaches only the model's address.
- Docker does not publish ports of internal-only containers, so `ingress` does it. Sandboxes
  reach those services as `host.openshell.internal`, which maps to 127.0.0.1 on the host.
- The gateway listens on loopback. `gateway-relay` and `ingress` carry the TLS connection
  through to it unchanged, so mTLS is end to end.

## Identities at the gateway

The gateway treats any valid client certificate as an administrator. The interceptor limits
what each certificate may write (`openshell/interceptor/rules.toml`), and all writes fail
while it is down.

| Certificate | Held by | May write |
|---|---|---|
| `openshell-client` | the operator's CLI | everything |
| `claw-openclaw` | OpenClaw | create, open SSH sessions in and delete `oc-` sandboxes with the approved policy, image and command, and no credentials |
| `claw-orchestrator` | the orchestrator | the same for the four kinds of `m-` job sandbox, and for `oc-` task sandboxes with the write token of one target repo |

The interceptor cannot see reads or streaming calls, so OpenClaw can run commands in any
sandbox. That is why no sandbox holds the `claw` user token.

## One token per task

The OpenShell plugin gives every sandbox it creates the same credentials, so it gets none to give.
The orchestrator creates the sandbox of each task itself, with the write token of that task's repo,
under the name the plugin derives from the session key. The plugin then adopts it. The orchestrator
deletes it when the task ends.

This relies on how the plugin names and recognises sandboxes, so its version is pinned. If that
changes, OpenClaw creates a sandbox without credentials: the task fails, and the run log says why.

Sessions that the maintenance run did not start, such as those of `main`, have no Git access.

## Credentials

| Credential | Held by | Reaches |
|---|---|---|
| `claw` Gitea user token | the orchestrator's container, no sandbox | API, pull requests, pushes to `claw/maintenance` |
| Read-write deploy token, one per repo | the gateway; the task sandboxes of that repo see a placeholder | git on one repo |
| Read-only deploy token, one per repo | the gateway; `audit`, `test` and `fix` see a placeholder | clone of one repo |
| OpenClaw gateway token | OpenClaw and the orchestrator | starting agent turns |

## Agents

- `main` talks with the user, keeps memory and delegates repo work. It is told not to work in
  repos itself.
- `task` does one item in a disposable sandbox, with no memory and no access to the
  workspace of `main`.

Both read `openclaw/workspace/AGENTS.md`, mounted read-only. Those instructions help, but they
are not a boundary.
