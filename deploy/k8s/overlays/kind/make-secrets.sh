#!/bin/sh
# Generate random passwords, an API key, a private CA and the Kafka certificate for the kind
# overlay. Writes ./secrets (git-ignored); prints nothing secret except where to find the key.
set -eu
cd "$(dirname "$0")"
[ -f secrets/keys.json ] && { echo "secrets/ exists; delete it to regenerate"; exit 0; }
mkdir -p secrets
umask 077
rand() { python3 -c 'import secrets; print(secrets.token_hex(16))'; }
echo "password=$(rand)" > secrets/db.env
{
  for u in admin producer ingest spark; do echo "$u=$(rand)"; done
} > secrets/kafka-users.env
NS=infraguard
uv run python -m infraguard.common.devcerts --out secrets \
  kafka "kafka.$NS.svc" "kafka.$NS.svc.cluster.local" >/dev/null
rm -f secrets/ca-key.pem  # nothing in the cluster needs to issue certificates
uv run python -m infraguard.api new-key --name ci --scopes read > secrets/new-key.txt
sed -n 's/^key (shown once, give it to the client): //p' secrets/new-key.txt > secrets/api-key.txt
sed -n 's/^config entry for INFRAGUARD_API_KEYS: \(.*\)$/[\1]/p' secrets/new-key.txt > secrets/keys.json
rm secrets/new-key.txt
echo "secrets written; the API key is in $(pwd)/secrets/api-key.txt"
