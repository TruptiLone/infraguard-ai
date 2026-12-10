# Authentication failures

**Severity:** varies. One client with a wrong key is low; every service failing to reach Kafka
is high.

## API (HTTP 401 / 403)

`infraguard_api_auth_failures_total{reason=...}` counts refused requests:

| reason | Meaning | Fix |
|---|---|---|
| `missing` | no `X-API-Key` header | send the header |
| `unknown` | key not in `INFRAGUARD_API_KEYS` | issue a key: add its SHA-256 hash to the secret (ADR-019) |
| `scope` | key valid, but lacks the scope for this route | issue a key with the right scope |

A sudden rise in `unknown` from one source may be someone guessing keys; check the API access
logs and rotate keys if one may have leaked. Keys are stored only as hashes, so a leaked secret
manifest does not reveal them.

Rotate a key: add the new hash next to the old one in `infraguard-api-keys`, roll out the API
(`kubectl -n infraguard rollout restart deploy/api`), move clients, then remove the old hash.

## Kafka (SASL / ACL)

| Log message | Meaning | Fix |
|---|---|---|
| `SASL authentication failed` | wrong username or password | check the service's `INFRAGUARD_KAFKA_PASSWORD` matches its user in the `kafka-users` secret |
| `TopicAuthorizationFailed` / `GroupAuthorizationFailed` | ACL missing | rerun the `kafka-init` job (`init.sh` is idempotent) |
| `SSL handshake failed` | CA mismatch or expired certificate | recreate the CA and broker certificate, restart Kafka and clients |

Each service has its own Kafka user (`producer`, `ingest`, `spark`) with only the ACLs it needs,
so a failure names the service. Rotate a password from inside the broker pod (see [shared commands](README.md#shared-commands)):
`/opt/kafka/bin/kafka-configs.sh --bootstrap-server 127.0.0.1:9094 --alter --add-config
'SCRAM-SHA-512=[password=...]' --entity-type users --entity-name <user>`, then update that
user's key in the `kafka-users` secret and restart the service.

## gNMI devices

`infraguard_gnmi_auth_failures_total{target=...}`: the device rejected the collector's
credentials. Check the username and password configured for that target.

## Confirm

The relevant counter stops increasing and the service reaches `Ready`.
