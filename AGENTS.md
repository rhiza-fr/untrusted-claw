# Setting up claw with your user

For a coding agent that installs or adapts this repo together with its user. People can
follow it too. The agents that claw itself runs read `openclaw/workspace/AGENTS.md`
instead: do not mix the two up.

claw has run on one site so far: Gitea and the model on the same LAN, over plain HTTP. Steps
marked **untested** follow from the code but nobody has done them. Say so when you reach one,
and check the result instead of assuming it.

## Rules

- Read [docs/architecture.md](docs/architecture.md) and
  [docs/securing-a-claw.md](docs/securing-a-claw.md) first. Tell the user about the open
  risks in the second one before they give claw a repo.
- Ask before every `sudo` command and every change to Gitea, and say what it changes.
- Secrets never go through the chat, a command line, a log or git. Let the user type them
  into the files of step 3, and check a file without printing it.
- When something is blocked, find out why. Do not widen a policy, an allowlist or
  `rules.toml`, turn off TLS or `enforcement: enforce`, or give OpenClaw the Gitea token
  to make an error go away.
- `generated/` is output. Change `.env` or the template, then run `python3 render.py`.

## 1. Check the host and ask the user

| Need | Check |
|---|---|
| Linux x86_64 with systemd, kernel 6.2+ with Landlock | `uname -mr`; `cat /sys/kernel/security/lsm` lists `landlock` |
| AppArmor | the same file lists `apparmor`. If not, see [Adapting](#adapting) |
| Docker 28+ with Compose, usable without sudo | `docker version`; `docker compose version` |
| Python 3.11+ with `venv`, git, openssl, curl | `python3 -m venv --help` |
| The user who runs claw has uid 1000 | `id -u`. The containers run as uid 1000 and read this user's certificates |
| Free loopback ports 3141, 5000, 17670, 17671, 18789 | `ss -ltn` |
| Free subnet 10.213.77.0/28 | `ip route` |

Ask the user for:

- the Gitea URL, and whether they own the repos there or need its owner for step 5;
- the model endpoint and the model name. The model has to be good at tool calls. Task
  sessions overflowed a 16k context; 64k worked;
- the repos to start with. Suggest one unimportant repo first. Each needs a `main`
  branch, a `uv.lock` and Python 3.12 to 3.14.

## 2. Settings and sandbox image

1. Copy `.env.example` to `.env` and fill it in, except `SANDBOX_IMAGE`. Get `GITEA_IP`
   and `MODEL_IP` with `getent ahostsv4 <host>` on the Docker host, and
   `GATEWAY_RELAY_BIND` with `ip -4 addr show docker0`.
2. Check the model endpoint: `curl -s <MODEL_BASE_URL>/models` lists `MODEL_NAME`.
3. `sh sandbox/build.sh`, and put the tag it prints in `.env`.
4. `python3 render.py`. Read the changes in `generated/` with the user: these files decide
   what claw can reach.

## 3. Gitea user and secrets

Not scripted. The user does this, you prepare it:

1. In Gitea, create a normal user named exactly `claw`. The name is fixed in the scripts.
   It must not be an administrator and must not belong to an organization.
2. As `claw`, create an access token with write access to repositories and issues, and
   nothing else.
3. Create the two secrets files before there is a secret to put in them:

   ```sh
   install -d -m 0700 ~/.config/claw
   (umask 077; echo "OPENCLAW_GATEWAY_TOKEN=$(openssl rand -hex 32)" > ~/.config/claw/openclaw.env
    echo "GITEA_TOKEN=" > ~/.config/claw/gitea-claw.env)
   ```

   Do not run it again over existing files. The user pastes the token of `claw` into
   `gitea-claw.env` with an editor. Only the orchestrator may read that file.

Check: both files have mode 0600, and
`grep -c '^GITEA_TOKEN=.' ~/.config/claw/gitea-claw.env` prints 1.

## 4. OpenShell on the host

`sudo openshell/install.sh` installs the gateway, the interceptor and the client
certificates. It adds a system user to the group `docker`, which is equivalent to root: tell
the user. `openshell/uninstall.sh` reverses it.

Check: `openshell status` works without sudo, and
`systemctl is-active openshell-gateway claw-interceptor` prints `active` twice.

Then import the credential profiles:

```sh
openshell profile import -f generated/openshell/profiles/gitea-lan-git.yaml
openshell profile import -f generated/openshell/profiles/gitea-lan-ro.yaml
```

## 5. Repos

`python3 orchestrator/add-repo.py` prepares every repo in `CLAW_REPOS`. It asks for a Gitea
token of the repo's owner, so the user runs it in their own terminal. Tell them first what it
changes: `claw` gets write access, **Gitea Actions is turned off for the repo**, `main` and
`claw/maintenance` become protected, and two deploy tokens are created. If the repo depends on
Actions, stop and discuss it: with Actions on, a pushed workflow can be a way out of the sandbox.

- It leaves an existing protection of `main` as it is. Check in Gitea that `claw` can neither
  push to `main` nor merge.
- It limits merging to the owner's own user name. For a repo of an **organization** that is not
  a user who can merge: change `attach()` to name real users (**untested**).
- A 404 on `keys/tokens` means that this Gitea has no deploy tokens. Upgrade it. Do not use the
  token of `claw` in the sandboxes instead.

Check: `openshell provider list` shows `gitea-git-<repo>` and `gitea-ro-<repo>`. The user
revokes the owner token when no more repos follow.

## 6. Start, and prove it

1. `sh observe/bring-up.sh` starts everything and asks for sudo once.
2. `python3 observe/record_run.py -- --dry-run` uses real sandboxes and pushes nothing. In the
   report, look at every DENIED line with the user.
3. `python3 observe/record_run.py -- --max-tasks 1` pushes `claw/maintenance` and opens a PR.
4. `sh demo/capture_interceptor_deny.sh` proves that the interceptor refuses OpenClaw's own
   certificate. It must end with one ALLOW and three DENY lines.
5. Only then `sudo orchestrator/install-timer.sh`, for a run every night at 03:00 UTC.

The setup is done when 2, 3 and 4 have worked. Tell the user which of them you did not run.

## Adapting

Change the template or the script, not `generated/`, and keep the change as small as these:

- **Gitea over HTTPS (untested).** `render.py` sets the port and the proxy rule. OpenShell ends
  the TLS connection in its own proxy to check the path, so git in the sandbox must trust
  OpenShell's certificate. Test a clone with the dry run. We found no documented way to make
  OpenShell trust a **private CA** for Gitea; the orchestrator's image would need that CA too.
- **Gitea over HTTP** sends the real token unencrypted across the network. Accept that only on
  a network the user trusts.
- **Model on the Docker host (untested).** Use `http://host.docker.internal:<port>/v1` with the
  docker0 address as `MODEL_IP`, and let the model server listen on that address. Do not let it
  listen on all interfaces.
- **Hosted model (untested).** Repo content then leaves the site: get the user's explicit yes.
  `openclaw/openclaw.json5` sends `apiKey: "none"`; read the key from a variable in
  `~/.config/claw/openclaw.env` instead. The proxy allows one address, and hosted endpoints
  often have several that change. Allow the host name in `proxy/squid.conf` for port 3129 rather
  than a wide address range.
- **Packages from a private index.** Sandboxes install only through devpi, which mirrors PyPI. Add
  the index to devpi and its host to `proxy/allowlist.txt`. The `relock` job only knows PyPI URLs.
- **No AppArmor on the host**, as on Fedora: `app_armor_profile` in `openshell/gateway.toml` has
  to change (**untested**). That removes a layer, so tell the user.
- **Subnet 10.213.77.0/28 is taken.** Change it in `compose.yaml`, `proxy/squid.conf` and
  `observe/record_run.py` together. If Squid does not recognize the orchestrator, it is denied.
- **Another time for the nightly run**: `OnCalendar` in `orchestrator/install-timer.sh`.
- **System packages for the tests**: add them to `sandbox/Dockerfile`, build, set the new tag.
- **GitHub, other languages, arm64, a branch other than `main`**: not supported. Each is a
  development project, not a setting. Say so instead of improvising.

## When something fails

| Symptom | Look at |
|---|---|
| A sandbox is denied with `differs from the approved sandbox in` | `.env` or a policy changed: run `sh observe/bring-up.sh` |
| `live policy differs from` | the profiles in the gateway are older than `generated/openshell/profiles`: update them ([docs/operations.md](docs/operations.md#update)) |
| OpenClaw restarts in a loop | `docker compose logs openclaw`, then validate `openclaw.json5` (docs/operations.md) |
| The model is not reached, or 403 from the proxy | `MODEL_IP` is not what the name resolves to; `docker compose exec proxy tail /var/log/squid/access.log` |
| Every write to the gateway fails | `systemctl status claw-interceptor`: it fails closed |
| A container cannot read a certificate | the user's uid is not 1000 |

More: the install gotchas in [docs/securing-a-claw.md](docs/securing-a-claw.md) and the logs in
[docs/operations.md](docs/operations.md#logs).

## Changing the code

Run `python3 test_render.py` and `python3 observe/test_record_run.py` (the second on Linux).
With `openshell-prover` (v0.1.13 release) on the PATH, `test_render.py` also checks every policy,
with its provider profile, against its boundary in `openshell/boundaries/`.
There are no tests here for the orchestrator and the interceptor, so follow a change to them with
step 6. Put no host names, addresses or repo names of a site in tracked files: they belong in `.env`.
