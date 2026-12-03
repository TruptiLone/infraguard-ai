# M9 learning note: Kubernetes, authentication and a secure supply chain

## What M9 adds
- `deploy/k8s/`: Kustomize manifests for every service, a `kind` overlay, and a CI job that
  deploys them to a fresh kind cluster and checks them from inside
  ([ADR-018](../adr/018-kubernetes-kustomize-kind.md)).
- API keys with scopes on every `/api/v1` route; Kafka with TLS, a SCRAM user per service and
  least-privilege ACLs ([ADR-019](../adr/019-api-keys-and-kafka-auth.md)).
- Readiness that waits for the database schema; worker liveness through a heartbeat file.
- CI: Trivy vulnerability scan and a CycloneDX SBOM of the image, a schema and
  misconfiguration check of the manifests, and a release workflow publishing images to
  GitHub Container Registry with SBOM and provenance.
- [Threat model](../threat-model.md).

## Concepts to be able to explain
- **Pod, Deployment, StatefulSet, Job.** A pod is one or more containers scheduled together.
  A Deployment keeps N identical, replaceable pods; a StatefulSet gives each pod a stable name
  and its own volume (databases, brokers); a Job runs to completion (migrations).
- **Three probes, three questions.** *Startup*: has it finished booting? *Readiness*: should it
  get traffic now? (no: it is removed from the Service, not restarted). *Liveness*: is it stuck
  for good? (yes: restart it). Putting a dependency check in liveness turns a database outage
  into a restart storm; put it in readiness.
- **Requests and limits.** Requests reserve capacity for scheduling; limits cap use. Going over
  the memory limit kills the container (OOMKilled); a CPU limit throttles it instead.
- **Rolling update.** New pods start, become ready, then old ones stop. `maxUnavailable: 0`
  keeps full capacity; the preStop pause covers the moment between a pod getting SIGTERM and
  the Service forgetting it.
- **PodDisruptionBudget.** Limits *voluntary* disruptions (node drains, evictions): "never
  take the API below 1 ready pod". It does not protect against crashes.
- **NetworkPolicy.** A firewall between pods, enforced by the network plugin. Without any
  policy every pod can reach every pod; one default-deny policy flips that.
- **Pod Security Admission.** The namespace label `enforce: restricted` makes the API server
  reject pods that run as root, keep capabilities or allow privilege escalation.
- **Authentication vs authorization.** Who are you (API key, SCRAM password) vs what may you
  do (scopes, Kafka ACLs). Least privilege: each service can do its job and nothing else.
- **Why hash API keys.** The server only needs to recognise a key, not know it. A leaked
  config then leaks nothing usable. Long random keys need no slow (bcrypt-style) hash.
- **Fail closed.** No keys configured means nobody gets in, not everybody.
- **SCRAM.** The client proves it knows the password without sending it; the broker stores a
  salted hash. TLS still matters: it proves the *broker* is genuine and encrypts the data.
- **SBOM and provenance.** A list of every package inside an image, and a signed record of how
  and from what source it was built. They answer "are we affected by CVE-X?" in minutes.
- **Kustomize vs Helm.** Patch plain YAML per environment vs render templates with values.

## Questions to test yourself
1. Why is the database check in the API's readiness probe and not in its liveness probe?
2. The health worker's metrics endpoint answers HTTP. Why is that not a good liveness probe?
3. Why do health and correlation use the `Recreate` strategy while the API uses a rolling one?
4. A PDB says `minAvailable: 1` and there are 2 API pods. What happens when you evict both
   at once? What if one pod is already crash-looping?
5. Why can't the ingest service write to `fleet.telemetry.raw`, even though it is "ours"?
6. What would an attacker who steals the `INFRAGUARD_API_KEYS` value be able to do?
7. Which of the threats in the threat model does a NetworkPolicy mitigate, and which does it not?
8. Trivy fails the build only on vulnerabilities that have a fix. What is the reasoning, and
   what is the risk?
9. What does kind not tell you about running this on a real cluster?

## What we measured (2026-12-03)
On a 2-vCPU GitHub runner with one kind node ([results](../results/m9-kubernetes.md)):
- From `kubectl apply` to all 10 simulated devices readable through the API: **83 s**.
- Replacing both API pods under steady load: **1,641 of 1,641** requests answered, in 11 s.
- NetworkPolicies: an unlabelled pod's connection to TimescaleDB or Kafka timed out; a
  labelled one connected. Pod Security rejected a root pod at the API server.
- The image scan's first real catch was a Debian package in the base image (fixed by
  upgrading packages at build time); its only Python-side finding was in Rust source the
  temporalio wheel ships but never runs, which we traced and removed rather than ignored.
