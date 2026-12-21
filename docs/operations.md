# Operations

How claw is configured, updated and run. The first installation is in
[AGENTS.md](../AGENTS.md). Commands run on the Docker host, from the checkout, as the user who
runs claw.

## Configuration

`.env` holds the settings of the site: Gitea, the model endpoint, the repos and the sandbox
image. It is git-ignored, so keep a copy elsewhere. `python3 render.py` fills it into the
policies, credential profiles, interceptor rules, `squid.conf` and agent instructions, and
writes them to `generated/`.

Secrets are not in `.env` but in `~/.config/claw`:

| File | Contents |
|---|---|
| `openclaw.env` | `OPENCLAW_GATEWAY_TOKEN` |
| `gitea-claw.env` | `GITEA_TOKEN` of the Gitea user `claw`. OpenClaw must not see it |
| `openshell/openclaw`, `openshell/orchestrator` | client certificates, written by `openshell/issue-client-certs.sh` |

## Update

`git pull`, then `sh observe/bring-up.sh`. It logs to `~/claw-runs`, renders `generated/`, asks
for sudo once, and recreates the containers. Do not run it during a maintenance run. A change to
`.env` is applied in the same way. Some changes need more:

- **Sandbox image** (`sandbox/Dockerfile` or `GITEA_URL`): bring-up stops and prints a tag. Set it
  as `SANDBOX_IMAGE` in `.env`, then run bring-up again.
- **OpenShell version or `gateway.toml`**: `python3 render.py`, then `sudo openshell/install.sh`.
- **Policy or interceptor rule**: bring-up runs `openshell/install-interceptor.sh`, which
  applies it. Until then, sandboxes with the new policy are denied. Existing sandboxes keep
  their old policy and image: delete them with `openshell sandbox delete <name>`.
- **`openclaw.json5`**: validate it first, because an invalid config crash-loops OpenClaw:

  ```sh
  docker run --rm --entrypoint sh -v $PWD/openclaw/openclaw.json5:/tmp/c.json5:ro \
    -e OPENCLAW_CONFIG_PATH=/tmp/c.json5 claw-openclaw -c 'openclaw config validate'
  ```

- **Credential profile** (`openshell/profiles`, or the address of Gitea): get the
  `resource_version` from `openshell profile export <id>`, then
  `openshell profile update -f generated/openshell/profiles/<id>.yaml <id>`.

## Run by hand

```sh
python3 observe/record_run.py -- --dry-run         # real sandboxes, pushes nothing
python3 observe/record_run.py -- --max-tasks 1     # options after -- go to claw_maint.py
docker compose exec -T openclaw openclaw agent --agent main --thinking off -m 'hello'
```

`claw/maintenance` is kept across runs, with `main` merged in. It is rebuilt from `main` on a
conflict or with `--fresh`. Commits pushed to it outside a run are dropped by the next one.

## Logs

| What | Where |
|---|---|
| Runs | `journalctl -u claw-maint`, and a report per run in `~/claw-runs` |
| Interceptor decisions | `journalctl -u claw-interceptor` |
| Gateway | `journalctl -u openshell-gateway` |
| A sandbox | `openshell logs <name>`, until the sandbox is deleted |
| Egress through Squid | `/var/log/squid/access.log` in the `proxy` container |

After an OpenShell or plugin upgrade, look for new `DENY` lines from the interceptor.

## Target repos

A target repo must be on the Gitea in `.env`, with a `main` branch, a `uv.lock` and Python
3.12 to 3.14. To attach one, add it to `CLAW_REPOS` in `.env`, then on the Docker host:

```sh
python3 orchestrator/add-repo.py <owner>/<repo>    # asks for a Gitea token of the owner
```

It gives the user `claw` write access, disables Actions, protects `main` (only the owner pushes and
merges) and `claw/maintenance` (only `claw` pushes), and stores a read-write and a read-only deploy
token as the providers `gitea-git-<repo>` and `gitea-ro-<repo>`. Two repos with the same name and
different owners are not supported.

Then run bring-up, so that the interceptor knows the repo. Repos are maintained one after
another, and the timer stops a run after 6 hours.

## Control UI

Provisional. `ssh -L 18789:127.0.0.1:18789 <host>`, open http://localhost:18789/ and paste
`OPENCLAW_GATEWAY_TOKEN`.

## Replacing certificates

The gateway cannot revoke a single certificate. If a client key may have leaked,
`sudo openshell/rotate-certs.sh` replaces the CA and every certificate. It restarts the
gateway, and refuses to run while there are sandboxes.
