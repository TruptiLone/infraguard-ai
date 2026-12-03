"""Deploy InfraGuard to a kind cluster and check what the manifests promise (M9).

Run by .github/workflows/k8s.yml after the cluster exists and the image is loaded:

    python benchmarks/k8s_checks.py --overlay deploy/k8s/overlays/kind > k8s-results.md

Every check runs inside the cluster, through Services and NetworkPolicies, the way real
clients do. Prints a Markdown report; exits 1 if any check fails.
"""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import textwrap
import threading
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

NS = "infraguard"
IMAGE = "infraguard:ci"


def kubectl(*args: str, stdin: str | None = None, check: bool = True) -> str:
    r = subprocess.run(  # noqa: S603
        ["kubectl", "-n", NS, *args],  # noqa: S607
        input=stdin,
        capture_output=True,
        text=True,
        check=False,
    )
    if check and r.returncode != 0:
        raise RuntimeError(f"kubectl {' '.join(args)} failed: {r.stderr.strip()}")
    return r.stdout + r.stderr if not check else r.stdout


@dataclass
class Check:
    name: str
    passed: bool
    detail: str


def run_pod(
    name: str,
    script: str,
    labels: dict[str, str] | None = None,
    timeout: int = 300,
    env: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Run a Python snippet in a restricted pod with the given labels; (phase, logs)."""
    pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": name, "labels": labels or {}},
        "spec": {
            "restartPolicy": "Never",
            "automountServiceAccountToken": False,
            "securityContext": {
                "runAsNonRoot": True,
                "runAsUser": 10001,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "probe",
                    "image": IMAGE,
                    "command": ["python", "-c", textwrap.dedent(script)],
                    "env": [{"name": k, "value": v} for k, v in (env or {}).items()],
                    "resources": {"limits": {"memory": "128Mi"}, "requests": {"cpu": "20m"}},
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "readOnlyRootFilesystem": True,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        },
    }
    kubectl("delete", "pod", name, "--ignore-not-found", "--wait=true")
    kubectl("apply", "-f", "-", stdin=json.dumps(pod))
    deadline = time.monotonic() + timeout
    phase = ""
    while time.monotonic() < deadline:
        phase = kubectl("get", "pod", name, "-o", "jsonpath={.status.phase}")
        if phase in ("Succeeded", "Failed"):
            break
        time.sleep(1)
    logs = kubectl("logs", name, check=False)
    kubectl("delete", "pod", name, "--wait=false")
    return phase, logs.strip()


CONNECT = """
import socket, sys
try:
    socket.create_connection((sys.argv[1] if len(sys.argv) > 1 else "{host}", {port}), timeout=5).close()
    print("open")
except OSError as e:
    print("blocked", type(e).__name__)
"""

HTTP = """
import json, os, urllib.request, urllib.error
def get(path, key=None):
    req = urllib.request.Request("http://api:8000" + path, headers={"X-API-Key": key} if key else {})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, json.load(r)
    except urllib.error.HTTPError as e:
        return e.code, None
key = os.environ["KEY"]
out = {"no_key": get("/api/v1/devices")[0], "bad_key": get("/api/v1/devices", key + "x")[0]}
status, body = get("/api/v1/devices?limit=500", key)
out["with_key"] = status
out["devices"] = len(body["items"]) if body else 0
print(json.dumps(out))
"""

LOAD = """
import json, os, time, urllib.request, urllib.error
key, end = os.environ["KEY"], time.monotonic() + float(os.environ["SECONDS"])
codes, errors, lat = {}, {}, []
while time.monotonic() < end:
    t = time.perf_counter()
    try:
        req = urllib.request.Request("http://api:8000/api/v1/health", headers={"X-API-Key": key})
        with urllib.request.urlopen(req, timeout=5) as r:
            codes[r.status] = codes.get(r.status, 0) + 1
    except urllib.error.HTTPError as e:
        codes[e.code] = codes.get(e.code, 0) + 1
    except Exception as e:
        errors[type(e).__name__] = errors.get(type(e).__name__, 0) + 1
    lat.append(time.perf_counter() - t)
    time.sleep(0.05)
lat.sort()
print(json.dumps({"requests": len(lat), "codes": codes, "errors": errors,
                  "p50_ms": round(lat[len(lat) // 2] * 1000, 1),
                  "p99_ms": round(lat[int(len(lat) * 0.99)] * 1000, 1)}))
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--overlay", default="deploy/k8s/overlays/kind")
    ap.add_argument("--load-seconds", type=float, default=90)
    args = ap.parse_args()
    key = (Path(args.overlay) / "secrets/api-key.txt").read_text().strip()
    checks: list[Check] = []
    numbers: list[tuple[str, str]] = []

    t0 = time.monotonic()
    subprocess.run(["kubectl", "apply", "-k", args.overlay], check=True, capture_output=True)  # noqa: S603,S607
    kubectl("wait", "--for=condition=complete", "job/migrate", "job/kafka-init", "--timeout=600s")
    t_jobs = time.monotonic() - t0
    kubectl("wait", "--for=condition=Available", "deployment", "--all", "--timeout=600s")
    t_ready = time.monotonic() - t0
    numbers += [
        ("apply to setup jobs complete (migrate, kafka-init)", f"{t_jobs:.0f} s"),
        ("apply to every Deployment available", f"{t_ready:.0f} s"),
    ]

    # Data flows end to end: simulator -> Kafka (TLS, SCRAM) -> ingest -> TimescaleDB -> API.
    t_data = None
    result: dict[str, Any] = {}
    while time.monotonic() - t0 < 900:
        phase, logs = run_pod("probe-api", HTTP, env={"KEY": key})
        result = json.loads(logs.splitlines()[-1]) if phase == "Succeeded" else {}
        if result.get("devices", 0) >= 10:
            t_data = time.monotonic() - t0
            break
        time.sleep(5)
    numbers.append(
        (
            "apply to all 10 simulated devices readable through the API",
            f"{t_data:.0f} s" if t_data else "not reached",
        )
    )
    checks.append(
        Check(
            "Telemetry flows simulator -> Kafka -> ingest -> DB -> API",
            t_data is not None,
            f"{result.get('devices', 0)} devices",
        )
    )
    checks.append(
        Check(
            "API refuses a missing key (401) and a wrong key (401)",
            result.get("no_key") == 401 and result.get("bad_key") == 401,
            f"no key {result.get('no_key')}, wrong key {result.get('bad_key')}",
        )
    )
    checks.append(
        Check(
            "API answers a valid key (200)",
            result.get("with_key") == 200,
            str(result.get("with_key")),
        )
    )

    # NetworkPolicies: only labelled clients may open a connection to the data stores.
    for host, port, label in [
        ("timescaledb", 5432, "infraguard.io/db-client"),
        ("kafka", 9092, "infraguard.io/kafka-client"),
    ]:
        script = CONNECT.format(host=host, port=port)
        _, unlabelled = run_pod(f"probe-{host}-deny", script)
        _, labelled = run_pod(f"probe-{host}-allow", script, labels={label: "true"})
        checks.append(
            Check(
                f"NetworkPolicy: {host}:{port} only from pods labelled {label}",
                unlabelled.startswith("blocked") and labelled == "open",
                f"unlabelled: {unlabelled}; labelled: {labelled}",
            )
        )

    # Pod Security Admission (restricted) rejects a pod that would run as root, even when
    # every other restricted setting is in place.
    root_pod = {
        "apiVersion": "v1",
        "kind": "Pod",
        "metadata": {"name": "probe-root"},
        "spec": {
            "restartPolicy": "Never",
            "securityContext": {
                "runAsNonRoot": False,
                "runAsUser": 0,
                "seccompProfile": {"type": "RuntimeDefault"},
            },
            "containers": [
                {
                    "name": "probe",
                    "image": IMAGE,
                    "command": ["id"],
                    "securityContext": {
                        "allowPrivilegeEscalation": False,
                        "capabilities": {"drop": ["ALL"]},
                    },
                }
            ],
        },
    }
    root = subprocess.run(  # noqa: S603
        ["kubectl", "-n", NS, "apply", "-f", "-"],  # noqa: S607
        input=json.dumps(root_pod),
        capture_output=True,
        text=True,
        check=False,
    ).stderr
    checks.append(
        Check(
            "Pod Security 'restricted' rejects a pod running as root",
            "violates PodSecurity" in root and "runAsNonRoot" in root,
            (root.strip().splitlines() or ["created (not rejected)"])[-1][:200],
        )
    )
    kubectl("delete", "pod", "probe-root", "--ignore-not-found", check=False)

    # PodDisruptionBudget: with 2 API pods, one may be evicted, the second must wait.
    pods = kubectl(
        "get",
        "pods",
        "-l",
        "app.kubernetes.io/name=api",
        "-o",
        "jsonpath={.items[*].metadata.name}",
    ).split()
    evictions = []
    for pod in pods[:2]:
        body = json.dumps(
            {
                "apiVersion": "policy/v1",
                "kind": "Eviction",
                "metadata": {"name": pod, "namespace": NS},
            }
        )
        out = subprocess.run(  # noqa: S603
            [  # noqa: S607
                "kubectl",
                "create",
                "--raw",
                f"/api/v1/namespaces/{NS}/pods/{pod}/eviction",
                "-f",
                "-",
            ],
            input=body,
            capture_output=True,
            text=True,
            check=False,
        )
        evictions.append(
            "evicted"
            if out.returncode == 0
            else ("refused by PDB" if "disruption budget" in out.stderr else out.stderr[:120])
        )
    checks.append(
        Check(
            "PDB: second API eviction refused while the first is replaced",
            evictions == ["evicted", "refused by PDB"],
            ", ".join(evictions),
        )
    )
    kubectl("rollout", "status", "deployment/api", "--timeout=300s")
    kubectl("wait", "--for=condition=Available", "deployment/api", "--timeout=300s")

    # Rolling restart of the API under steady load: readiness, maxUnavailable 0 and the
    # preStop pause should keep every request answered.
    load: dict[str, Any] = {}

    def run_load() -> None:
        env = {"KEY": key, "SECONDS": str(args.load_seconds)}
        phase, logs = run_pod("probe-load", LOAD, env=env, timeout=int(args.load_seconds) + 300)
        if phase == "Succeeded":
            load.update(json.loads(logs.splitlines()[-1]))

    loader = threading.Thread(target=run_load)
    loader.start()
    time.sleep(15)
    t_roll = time.monotonic()
    kubectl("rollout", "restart", "deployment/api")
    kubectl("rollout", "status", "deployment/api", "--timeout=300s")
    t_roll = time.monotonic() - t_roll
    loader.join()
    ok = load.get("codes", {}).get("200", 0)
    failed = load.get("requests", 0) - ok
    numbers += [
        ("API rolling restart (2 pods) duration", f"{t_roll:.0f} s"),
        (
            "Requests during the restart window",
            f"{load.get('requests', 0)} (p50 {load.get('p50_ms')} ms, p99 {load.get('p99_ms')} ms)",
        ),
        ("Failed requests during the restart", f"{failed} {load.get('errors') or ''}".strip()),
    ]
    checks.append(
        Check(
            "Rolling restart of the API under load drops no request",
            bool(load) and failed == 0,
            f"{ok}/{load.get('requests', 0)} answered 200",
        )
    )

    restarts = kubectl(
        "get",
        "pods",
        "-o",
        "jsonpath={range .items[*]}{.metadata.name}={.status.containerStatuses[*].restartCount}{'\\n'}{end}",
    )
    restarted = [
        line
        for line in restarts.splitlines()
        if "=" in line and any(c not in "0 " for c in line.split("=", 1)[1])
    ]
    numbers.append(("Container restarts during the run", ", ".join(restarted) or "none"))

    print("# M9 kind deployment checks\n")
    print(
        f"Run {datetime.now(UTC):%Y-%m-%d %H:%M} UTC, GitHub run {os.environ.get('GITHUB_RUN_ID', 'local')}, "
        f"{os.cpu_count()} vCPUs, {platform.machine()}, kind single node.\n"
    )
    print("| Check | Result | Detail |\n|---|---|---|")
    for c in checks:
        print(f"| {c.name} | {'pass' if c.passed else '**FAIL**'} | {c.detail} |")
    print("\n| Measure | Value |\n|---|---|")
    for k, v in numbers:
        print(f"| {k} | {v} |")
    return 0 if all(c.passed for c in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
