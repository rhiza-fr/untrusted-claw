#!/usr/bin/env python3
"""OpenShell gateway interceptor: limits what the claw services may write through the gateway.

The gateway calls this service before it applies a write and refuses the write when this
service denies it or does not answer (fail_closed in gateway.toml). rules.toml says who may
do what. Streaming calls, reads and a few writes (sandbox templates, secrets, workspaces)
never reach an interceptor in v0.1.12.

Usage: claw_interceptor.py RULES POLICY_DIR SOCKET
       claw_interceptor.py --check RULES POLICY_DIR
"""

import os
import re
import socket
import sys
import tomllib
from concurrent import futures
from pathlib import Path

import grpc
import yaml
from google.protobuf.json_format import MessageToDict

import interceptor_pb2 as pb

SERVICE = "openshell.gateway_interceptor.v1.GatewayInterceptor"
# Every write v0.1.12 can intercept (crates/openshell-gateway-interceptors/src/routes.rs).
# gateway.toml lists the same ones; the gateway does not start if the two differ.
RPCS = ["openshell.v1.SandboxUpdates/UpdateSandbox"] + [
    "openshell.v1.OpenShell/" + method
    for method in (
        "CreateSandbox", "AttachSandboxProvider", "DetachSandboxProvider", "DeleteSandbox",
        "StopSandbox", "StartSandbox", "SuspendSandbox", "ResumeSandbox", "CreateSshSession",
        "ExposeService", "DeleteService", "RevokeSshSession", "CreateProvider",
        "ImportProviderProfiles", "UpdateProviderProfiles", "UpdateProvider",
        "ConfigureProviderRefresh", "RotateProviderCredential", "DeleteProviderRefresh",
        "DeleteProvider", "DeleteProviderProfile", "UpdateConfig", "SubmitPolicyAnalysis",
        "ApproveDraftChunk", "RejectDraftChunk", "ApproveAllDraftChunks", "EditDraftChunk",
        "UndoDraftChunk", "ClearDraftChunks",
    )
]
# Sandbox supervisors authenticate with a token the gateway issued, and the gateway limits
# each to its own sandbox.
SUPERVISOR_KINDS = {"sandbox", "supervisor", "supervisor_registration"}


def take(source, where, **fields):
    """Rename the keys of a policy mapping; an unknown key is an error, not a silent gap."""
    unknown = set(source) - set(fields)
    if unknown:
        raise ValueError(f"{where}: cannot compare {sorted(unknown)}; teach claw_interceptor.py about it")
    return {fields[key]: value for key, value in source.items()}


def endpoint_json(endpoint, where):
    out = take(endpoint, where, host="host", port="port", protocol="protocol", enforcement="enforcement",
               access="access", allowed_ips="allowedIps", rules="rules")
    out["ports"] = [out["port"]]
    if "enforcement" in out:
        out["enforcement"] = "NETWORK_ENFORCEMENT_MODE_" + out["enforcement"].upper().replace("-", "_")
    if "access" in out:
        out["access"] = "NETWORK_ACCESS_PRESET_" + out["access"].upper().replace("-", "_")
    return out


def policy_json(policy, where):
    """A policy file as the protobuf JSON the gateway shows to interceptors."""
    out = take(policy, where, version="version", filesystem_policy="filesystem", landlock="landlock",
               network_policies="networkPolicies")
    if "landlock" in out:
        out["landlock"] = take(out["landlock"], where, compatibility="compatibility")
    if "filesystem" in out:
        out["filesystem"] = take(out["filesystem"], where, include_workdir="includeWorkdir",
                                 read_only="readOnly", read_write="readWrite")
    networks = {}
    for name, rule in out.get("networkPolicies", {}).items():
        rule = take(rule, f"{where} {name}", endpoints="endpoints", binaries="binaries")
        rule["endpoints"] = [endpoint_json(e, f"{where} {name}") for e in rule["endpoints"]]
        networks[name] = {"name": name, **rule}
    if networks:
        out["networkPolicies"] = networks
    return out


class Rules:
    def __init__(self, path, policies):
        rules = tomllib.loads(Path(path).read_text(encoding="utf-8"))
        self.operators = set(rules["operators"])
        self.restricted = {entry["subject"] for entry in rules["sandbox"]}
        self.sandboxes = []
        # An entry with {repo} in its providers stands for one entry per target repo.
        per_repo = [{**entry, "providers": [p.replace("{repo}", repo) for p in entry["providers"]]}
                    for entry in rules["sandbox"] if "{repo}" in str(entry.get("providers")) for repo in rules["repos"]]
        for entry in [e for e in rules["sandbox"] if "{repo}" not in str(e.get("providers"))] + per_repo:
            policy = yaml.safe_load((Path(policies) / entry["policy"]).read_text(encoding="utf-8"))
            spec = {
                "template": {"image": rules["image"]},
                "policy": policy_json(policy, entry["policy"]),
                "restartPolicy": "SANDBOX_RESTART_POLICY_NEVER",
            }
            spec.update({key: entry[key] for key in ("providers", "command") if key in entry})
            self.sandboxes.append((entry["subject"], re.compile(entry["name"]), spec))

    def denial(self, principal, method, operation):
        """Why this write is refused, or None if it is allowed."""
        kind, subject = principal.get("kind"), principal.get("subject")
        if kind in SUPERVISOR_KINDS:
            return None
        if kind != "user" or subject not in self.operators | self.restricted:
            return "this caller may not write"
        if subject in self.operators:
            return None
        if method == "RevokeSshSession":
            return None  # names no sandbox, but works only for a caller who has the session token
        if method not in ("CreateSandbox", "DeleteSandbox", "CreateSshSession"):
            return f"{subject} may not call {method}"
        name = operation.get("sandbox" if method == "CreateSshSession" else "name", "")
        specs = [spec for owner, pattern, spec in self.sandboxes if owner == subject and pattern.fullmatch(name)]
        if not specs:
            return "sandbox name is not an approved one"
        if method != "CreateSandbox":
            return None
        got = {key: value for key, value in operation.items() if key not in ("annotations", "requestId")}
        # It must match one approved sandbox completely; the reason names the closest one's differences.
        wrong = min((differences(got, name, spec) for spec in specs), key=len)
        return f"differs from the approved sandbox in: {', '.join(wrong)}" if wrong else None


def differences(got, name, spec):
    """The fields in which a CreateSandbox request differs from an approved sandbox."""
    want = {"workspaceScope": {"workspace": "default"}, "name": name, "spec": spec}
    if got == want:
        return []
    have = got.get("spec", {})
    wrong = [key for key in sorted(set(got) | set(want)) if key != "spec" and got.get(key) != want.get(key)]
    wrong += ["spec." + key for key in sorted(set(have) | set(spec)) if have.get(key) != spec.get(key)]
    return wrong or ["spec"]


def describe(request, context):
    return pb.InterceptorManifest(
        name="claw",
        failure_policy="fail_closed",
        bindings=[
            pb.InterceptorBinding(id=rpc.split("/")[1], selector=pb.InterceptorSelector(rpc=rpc),
                                  phases=[pb.GATEWAY_INTERCEPTOR_PHASE_VALIDATE])
            for rpc in RPCS
        ],
        extension=pb.PeerMetadata(
            protocol_version=pb.ProtocolVersion(major=1, minor=0),
            implementation_name="claw/interceptor",
            implementation_version="1",
            supported_capabilities=["openshell.gateway-interceptor.contract"],
        ),
    )


def evaluator(rules):
    def evaluate(request, context):
        principal = dict(request.principal)
        operation = MessageToDict(request.validate.proposed_operation)
        reason = rules.denial(principal, request.method, operation)
        if reason or principal.get("subject") in rules.restricted:
            target = operation.get("name") or operation.get("sandbox") or "-"
            # repr: names come from the caller, so they must not be able to forge log lines.
            print(f"{'DENY' if reason else 'ALLOW'} {principal.get('subject') or principal.get('kind')!r} "
                  f"{request.method} {target!r}{': ' + reason if reason else ''}", flush=True)
        return pb.InterceptorResult(allowed=not reason, reason=f"claw interceptor: {reason}" if reason else "",
                                    status_code="PERMISSION_DENIED" if reason else "")
    return evaluate


def unary(function, request, response):
    return grpc.unary_unary_rpc_method_handler(function, request.FromString, response.SerializeToString)


def notify_ready():
    address = os.environ.get("NOTIFY_SOCKET")
    if address:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(b"READY=1", "\0" + address[1:] if address[0] == "@" else address)


def main():
    if sys.argv[1] == "--check":
        print(f"rules ok: {len(Rules(*sys.argv[2:4]).sandboxes)} approved sandboxes")
        return
    rules = Rules(*sys.argv[1:3])
    server = grpc.server(futures.ThreadPoolExecutor(4))
    server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(SERVICE, {
        "Describe": unary(describe, pb.DescribeRequest, pb.InterceptorManifest),
        "Evaluate": unary(evaluator(rules), pb.InterceptorEvaluation, pb.InterceptorResult),
    }),))
    server.add_insecure_port("unix:" + sys.argv[3])
    server.start()
    notify_ready()
    server.wait_for_termination()


if __name__ == "__main__":
    main()
