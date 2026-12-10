# Threat model

- Date: 2026-12-03 (M9), reviewed 2026-12-10 (M11: agents and the first write route). Review at
  every milestone that adds an entry point or a write path.
- Method: STRIDE per trust boundary, then what is mitigated, how it is verified, and what is
  still open. "Verified" points to a test or CI check, not to intent.

## What we protect
| Asset | Why it matters |
|---|---|
| Telemetry and health state (TimescaleDB) | Wrong data hides failures or triggers false incidents; operators act on it. |
| Device configurations and diffs | Reveal the network's security posture; secrets are redacted (ADR-017) but structure is sensitive. |
| Device credentials (gNMI) | Read access to every device; a wrong one locks accounts (ADR-016). |
| Service credentials | Kafka passwords, the database password, API keys. |
| Incident decisions and audit trail | Approvals must be attributable (M7) and, from M11, gate changes. |
| Images and the build pipeline | Whatever CI builds runs with all of the above. |

## Trust boundaries and data flows
```
devices --gNMI/TLS--> collector --Kafka/TLS+SCRAM--> ingest --SQL--> TimescaleDB <--SQL-- API <--HTTP+key-- clients
simulator / dataset replay ----^                    spark ----^         health, correlation, security ----^
                                                                       GitHub Actions --> ghcr.io images --> cluster
```
1. **Devices to collector**: the device network, untrusted.
2. **Producers to Kafka, Kafka to consumers**: the cluster network.
3. **Services to TimescaleDB**: the cluster network.
4. **Clients to the API**: whoever can reach the Service (an ingress, a port-forward).
5. **Source to running image**: GitHub, Actions, the registry, the base images.
6. **Agents to the model provider and back** (M11): prompts and tool results leave the
   cluster; model output comes back and must be treated as untrusted input.

## Threats and mitigations
| # | Boundary | STRIDE | Threat | Mitigation | Verified by |
|---|---|---|---|---|---|
| T1 | 4 | Information disclosure | Anyone who reaches the API reads the fleet's data. | API keys with scopes; fail closed with no keys; only key hashes configured (ADR-019). | `tests/unit/test_api_auth.py`; kind check "API refuses a missing key" |
| T2 | 4 | Spoofing | A leaked key is used by someone else. | Keys name their client and every request is logged with that name; revoke by removing the entry. | Access log fields in `api/app.py` |
| T3 | 2 | Spoofing / tampering | A pod or host forges telemetry into `fleet.telemetry.raw`. | TLS + SCRAM on every reachable listener; only `producer` may write the topic. | `test_acls_keep_each_service_to_its_job` |
| T4 | 2 | Elevation of privilege | The ingest service, which parses untrusted input, is compromised and writes telemetry. | ingest can read raw and write only the invalid topic. | same test (`TOPIC_AUTHORIZATION_FAILED`) |
| T5 | 2 | Information disclosure | Telemetry read on the wire or by a fake broker. | TLS 1.2+, clients verify the CA and the broker's hostname. | `test_wrong_password_untrusted_ca_and_plaintext_get_nothing` |
| T6 | 3 | Elevation of privilege | Any compromised pod connects straight to the database or Kafka. | NetworkPolicies: default deny, only labelled clients reach each store. | kind checks "NetworkPolicy: timescaledb / kafka" |
| T7 | all | Elevation of privilege | A container escape via root, capabilities or a writable filesystem. | Non-root, read-only root fs, no capabilities, seccomp, no service-account token; namespace enforces Pod Security `restricted`. | kind check "rejects a root pod"; Trivy config scan in CI |
| T8 | 5 | Tampering | A known-vulnerable dependency or base image ships. | Trivy fails CI on fixable HIGH/CRITICAL in the service image; SBOM per build; images carry provenance. | CI `docker` job; `release.yml` |
| T9 | 1 | Spoofing | A fake device answers the collector. | `tls` mode pins a CA and checks the name; `skip-verify` is lab-only (ADR-016). | `test_tls_modes` |
| T10 | 1 | Denial of service | Retrying a wrong device password locks the account. | Stop after 3 rejections, wait 15 min between (ADR-016); fleet-wide rejection finding. | `test_rejected_credentials_stop_after_three_attempts`, `test_collector_status_becomes_findings` |
| T11 | 1 | Tampering | The collector changes device configuration. | The client has no `Set`; lab devices count attempts. | `test_streams_mapped_events_and_never_writes` |
| T12 | 4 | Denial of service | One request scans the whole hypertable. | Bounded time ranges and row limits on every query. | `tests/integration/test_api.py` |
| T13 | 2 | Denial of service | Malformed events stop ingestion. | Invalid events go to the DLQ with a reason; offsets commit after the DB. | `test_events_land_in_timescale_and_bad_ones_in_dlq` |
| T14 | all | Information disclosure | Secrets in git, images or logs. | Settings from env/Secrets; `SecretStr`; generated kind secrets are git-ignored; secret config values redacted in diffs. | `test_load_targets` (no password in repr), `.gitignore` |
| T15 | 6 | Tampering / elevation | Prompt injection: text in telemetry or config (an interface description) tells an agent to do something. | Agents can only read: read-scope key, GET-only client, per-role tool allowlist; proposals pass code checks and a human. | `test_a_tool_outside_the_role_is_refused_and_never_called`, `test_reader_is_get_only_and_stays_inside_the_api` |
| T16 | 6 | Tampering | The model names a device that does not exist, or the wrong one, and a person approves it in a hurry. | Grounding check: every named device must appear in the evidence; otherwise the action becomes `investigate`. | `test_an_invented_target_is_downgraded_to_investigate`, `test_reports_naming_unseen_devices_block_any_change` |
| T17 | 4 | Spoofing / repudiation | Someone approves a change as another person, or denies approving it. | Decisions need a `write`-scope key; the approver is the key's name, not a typed field; every decision is in the hash-chained audit log. | `test_decisions_need_the_write_scope_and_record_the_key_name` |
| T18 | 3 | Tampering | The agent audit trail is edited after the fact. | Triggers refuse UPDATE, DELETE and TRUNCATE; each row hashes the previous one; the workflow keeps the head hash. | `test_self_defending_config_end_to_end`, `test_audit_chain_detects_edits_and_gaps` |
| T19 | 6 | Denial of service (cost) | A looping agent spends without limit. | Per-agent turn, tool-call and token budgets; at most 2 attempts per agent activity; no key means no spend (rule fallback). | `test_token_budget_ends_the_run`, `test_turn_limit_ends_the_run`, `test_tool_call_budget` |

## Accepted risks and open items
- **Data sent to the model provider (M11).** Agent prompts carry incident, health, metrics and
  redacted config data to the model API. Acceptable for this lab; a real deployment needs
  the provider's data-retention terms reviewed and possibly an allowlist of fields.
- **No device writes yet.** The restore plan is a dry run (ADR-023); the first real write path
  will need its own threat review (locking, rollback, blast radius).
- **Kafka loopback listeners.** Inter-broker and controller traffic is plaintext on
  127.0.0.1 inside the broker container, as the `ANONYMOUS` super user. Fine for one broker;
  a multi-broker cluster needs TLS (mTLS) on those listeners.
- **The database** uses one password-authenticated role for every service, without TLS.
  Next: a role per service with only its tables, and `sslmode=verify-full`.
- **API keys never expire.** Rotation is manual (ADR-019). People will need SSO (OIDC)
  before the API gets any write endpoint used by humans.
- **Egress is open.** NetworkPolicies restrict who may connect to the data stores, not where
  a compromised pod may connect to. Next: egress policies allowing only DNS and the stores.
- **`/metrics` is unauthenticated** inside the cluster; workers' metrics ports only accept
  pods labelled `infraguard.io/scraper`, but the API's metrics share its public port.
- **The Spark image** is scanned report-only; its JVM dependency tree has findings we track
  rather than block on.
- **Dev certificates** come from a throwaway CA (`infraguard.common.devcerts`); production
  certificates come from the organisation's CA or cert-manager, with rotation.
- **Images are published but not signed.** Next: cosign keyless signing and admission
  verification.
- **M11 agents** will add the first write path (proposals and approved changes). Their
  guardrails (read-only tools by default, audit log, human approval) get their own review.
