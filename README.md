# untrusted-claw

OpenClaw agents that maintain and harden git repos, unattended and contained. Every task
runs in its own NVIDIA OpenShell sandbox with a deny-by-default policy, and a script, not
the model, decides which work is kept. A person merges.

**Status: experimental.** Works for me, as a test! It runs every night on one host, for four repos.
See [AGENTS.md](AGENTS.md) to adapt it to your needs, and [Known limits](#known-limits).

## Why

1. **Can a claw be secured?** Can an agent that holds credentials, reads untrusted content
   and can send data out be contained well enough to run unattended?
2. **Can a claw make other code more secure?** Can it keep the repos it maintains free of
   packages with known vulnerabilities, failing tests and lint? It does not look for malicious
   code. [cq](https://github.com/rhiza-fr/py-cq) can also scan for committed secrets with its
   Kingfisher add-on, which the sandbox image does not include yet.

The second question tests the first: a repo with compromised code is also an attack on the
claw that works on it, and a compromised claw could compromise every other repo it maintains.

## What a run does

For each repo, `orchestrator/claw_maint.py`:

1. audits the locked dependencies and bumps the ones with fixable advisories;
2. applies `ruff check --fix` and `ruff format`;
3. gives OpenClaw task sessions one item each: a failing test, or a defect found by
   [cq](https://pypi.org/project/python-code-quality/);
4. checks every result in a fresh clone, and rejects work that adds a test failure, drops a
   test, lowers the quality score, does not fix its item, edits files its item does not name, or
   touches `uv.lock` or CI files;
5. opens or updates one pull request, with a `claw/gate` commit status.

As tested, only Python repos that use uv are supported, hosted on Gitea.

## Setting it up

You bring a Gitea, an OpenAI-compatible model endpoint and a Linux host. Your settings go in
`.env` (from `.env.example`), and `render.py` turns them into policies and proxy rules.
[AGENTS.md](AGENTS.md) has the steps, including those that are not scripted. It is written so
that a coding agent can do the setup with you.

## How it is contained

The model will be fooled sooner or later, so nothing below depends on it behaving well.

1. **One sandbox per task.** Each task runs in a new [OpenShell](https://github.com/NVIDIA/OpenShell)
   sandbox that reaches one repo, a read-only package mirror and the model. Everything else is
   denied. The sandbox is deleted when the task ends.
2. **No real tokens inside.** A sandbox sees a placeholder. OpenShell inserts the real token on the
   way out, and that token opens one repo.
3. **OpenClaw is boxed in too.** It runs in a container without capabilities or a Docker socket, and
   the model is the only outside address it can reach. An interceptor at the OpenShell gateway lets
   it create the approved sandboxes and no others.
4. **A script decides.** The orchestrator has its own container and holds the only token that can
   open a pull request. It accepts work that passes the checks above, whatever the model says.
5. **A person merges.** `main` is protected.

The model endpoint is yours to choose. With a local model, repo content is not sent to a provider.

[docs/architecture.md](docs/architecture.md) explains each boundary. [demo/README.md](demo/README.md)
runs a planted attack against them.

## Known limits

- **Package names can carry data out.** Installing a package means asking for it by name. In the demo,
  this is the one request that gets through.
- **File rules are best effort.** OpenShell applies Landlock where it can. The policies do not require
  it yet, so check the sandbox log on your host.
- **Tested on one site**, with Gitea over HTTP on a local network. The steps in
  [AGENTS.md](AGENTS.md) that nobody has tried are marked.
- **OpenShell is held at v0.1.12**, the last release that ships the Docker driver.
- **No tests here for the orchestrator and the interceptor.** Follow a change to them with a dry run.

The full list, with what each one allows, is in [docs/securing-a-claw.md](docs/securing-a-claw.md).

## Documentation

- [AGENTS.md](AGENTS.md): setting it up, and adapting it to your site
- [docs/architecture.md](docs/architecture.md): the parts, networks, identities and credentials
- [docs/securing-a-claw.md](docs/securing-a-claw.md): unsafe defaults, gotchas, mitigations, open risks
- [docs/operations.md](docs/operations.md): deploying, updating, running, and preparing a repo
- [docs/observability.md](docs/observability.md): recording a run, and what each log shows
- [docs/nemoclaw.md](docs/nemoclaw.md): how this differs from NVIDIA's reference stack
- [demo/README.md](demo/README.md): a real fix and a contained attack in one recorded run

## Files

- [compose.yaml](compose.yaml): OpenClaw, the orchestrator, the egress proxy, the package mirror,
  and an optional Docker Hub cache in the Compose profile `cache`
- [.env.example](.env.example): the settings of a site. [render.py](render.py) fills them into the
  templates and writes `generated/`, which the containers and the host use
- [openclaw/](openclaw): image, config and agent instructions
- [openshell/](openshell): the host install of the OpenShell gateway, its interceptor, the sandbox
  policies and the credential profiles
- [orchestrator/](orchestrator): the maintenance run, its job scripts and its timer
- [sandbox/](sandbox): the image that tasks and jobs run in
- [proxy/](proxy), [ingress/](ingress), [gateway-relay/](gateway-relay), [devpi/](devpi): networking
  and the package cache
- [observe/](observe): records a run from outside the claw and writes a report

Requirements: a Linux x86_64 host with systemd, Docker 28+, kernel 6.2+ with Landlock, and an
OpenAI-compatible model endpoint.

## License

MIT, see [LICENSE](LICENSE). `openshell/interceptor/interceptor.proto` is an excerpt of
[NVIDIA/OpenShell](https://github.com/NVIDIA/OpenShell) (Apache-2.0).
