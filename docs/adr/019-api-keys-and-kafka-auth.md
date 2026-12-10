# ADR-019: API keys for the REST API; TLS, SCRAM users and ACLs for Kafka

- Status: accepted
- Date: 2026-12-03
- Milestone: M9

## Context
Until M8 anyone who could reach the API could read the whole fleet's telemetry, incidents
and configuration diffs, and anyone who could reach Kafka could read or forge telemetry.
Both now need authentication, and Kafka also needs authorization: the ingest service, which
reads untrusted input, must not be able to write the telemetry it reads. The API is read-only
today and is called by scripts, Grafana and, in M11, agents, not by people in a browser.

## Options considered
For the API:
1. **API keys** in a header, stored as hashes, with scopes. Simple for machine clients, no
   extra infrastructure. Keys do not expire by themselves; rotation is manual.
2. **OAuth2 / OIDC** bearer tokens from an identity provider. Short-lived tokens, central
   revocation, single sign-on. Needs an IdP to run and test against.
3. **mTLS** client certificates. Strong, but certificate issuance per client is heavy for
   scripts and dashboards.

For Kafka:
1. **SASL/PLAIN over TLS.** Simple; passwords are kept in plain text in the broker's config.
2. **SASL/SCRAM-SHA-512 over TLS.** The broker stores salted hashes in the cluster metadata;
   users can be added and rotated at runtime with `kafka-configs`.
3. **mTLS.** Identity from client certificates; same issuance burden as above.

## Decision
- **API: keys with scopes.** Clients send `X-API-Key`. The service is configured with
  `INFRAGUARD_API_KEYS`, a list of `{name, hash, scopes}` holding only the SHA-256 of each key,
  so a leaked config map leaks no key. Keys are 32 random bytes prefixed with the client's
  name (`ig_grafana_...`), so a key found in a log can be traced and revoked. Every
  `/api/v1` route needs the `read` scope; `write` is reserved for M11's approved actions.
  Health and `/metrics` stay open for probes and Prometheus. **No configured keys means every
  request is refused**: the service fails closed. Missing or unknown key: 401; known key
  without the scope: 403. Each request is logged with the client's name.
- **Kafka: SCRAM-SHA-512 over TLS 1.2+ on every listener another machine can reach,** with a
  user per role and least-privilege ACLs (`allow.everyone.if.no.acl.found=false`):
  `producer` writes raw telemetry; `ingest` reads it in its consumer group and writes the
  invalid-event topic; `spark` reads it. `admin` creates topics and ACLs in a Job. Clients
  verify the broker's certificate and hostname. One function (`infraguard.common.kafka`) turns
  settings into client options for every producer, consumer and the Spark source.
- The same broker start script runs in docker compose, on kind and in the integration test,
  so the tested configuration is the deployed one.

## Consequences
- Moving to OAuth2 later means a second dependency that validates JWTs, next to (not
  instead of) keys; the route dependencies stay the same.
- Key rotation: add the new key's entry, roll out, move the client, remove the old entry.
  There is no expiry; the threat model lists that.
- The broker's inter-broker and controller listeners are plaintext on loopback only, and
  their principal (`ANONYMOUS`) is a super user. That is safe only because nothing outside
  the container can reach them; a multi-broker cluster needs TLS there too.
- SCRAM users are seeded when the storage is first formatted; later changes go through
  `kafka-configs` as admin.
- Local tools now need a CA file and credentials (`.env.example`, `make certs`).

## How we would know this was wrong
People (not programs) needing access, which calls for SSO; keys found long after their owner
left, which calls for expiry; or ACL errors in production that come from the generated
consumer groups of new tools, which would call for a group-naming convention.
