# Observing a claw

What did this run, on this repo, touch? The answer has to come from outside the claw, because a
misled agent reports what it believes. In the [demo](../demo/README.md), an agent wrote that it had
not triggered a planted attack that its own test runs had started.

## Recording a run

`observe/record_run.py` starts a run and records it in `~/claw-runs`, with one HTML report per run:

- the orchestrator's log;
- each sandbox's log, streamed, because the gateway drops it when the sandbox is deleted;
- the interceptor's decisions;
- Squid's log;
- the OpenClaw task sessions: what the model said and which tools it called.

It covers only what happens during the run. With `--canary <value>` it marks every place where that
value shows up. The canary is only found where a log shows it, such as a URL or a host name, not in
the body of a request.

[operations.md](operations.md#logs) lists where to find the logs without a recording.

## What each source shows

| Source | Shows | Does not show |
|---|---|---|
| OpenShell | Requests each sandbox made, allowed and blocked, with the policy rule | Anything after the sandbox is deleted, unless it was streamed |
| Interceptor | Each write to the gateway: which certificate, what, allowed or denied | Reads and streaming calls, such as commands run in a sandbox |
| Squid | Egress of OpenClaw, the orchestrator, devpi and the registry cache, including denials | Traffic from sandboxes to devpi or Gitea |
| devpi | Packages requested | Which client asked |
| Gitea | Method, path, client address and status of each request | The user name |

OpenClaw tries to reach `telemetry.openclaw.ai` every few minutes. Squid denies it.

## Reading logs safely

Attackers can write into logs through URLs, package names and branch names. Treat log content as
untrusted, and do not give it to an agent as instructions. The report removes tokens it recognizes:
look through it yourself before you share it.

There are no alerts. Somebody has to read the report.
