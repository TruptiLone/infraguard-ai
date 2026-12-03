#!/bin/sh
# Start a single-node KRaft broker where every client connection is TLS + SCRAM (ADR-019).
#
# Used unchanged by docker compose, the kind cluster and the integration test.
# Environment:
#   KAFKA_ADVERTISED          host:port clients inside the network use (e.g. kafka:9092)
#   KAFKA_EXTERNAL_ADVERTISED optional host:port for a second listener on :29092 (host access)
#   KAFKA_USERS               SCRAM users created at first start, e.g. "admin producer ingest"
#   KAFKA_PASSWORD_<USER>     password of each user (upper-case name); letters/digits only
#   KAFKA_CERTS               directory with kafka.pem (key + chain); default /etc/kafka/certs
#   KAFKA_CLUSTER_ID          optional; fixed so a restart reuses the formatted volume
set -eu

: "${KAFKA_ADVERTISED:?set KAFKA_ADVERTISED}"
: "${KAFKA_USERS:?set KAFKA_USERS}"
CERTS="${KAFKA_CERTS:-/etc/kafka/certs}"
DATA="${KAFKA_DATA:-/var/lib/kafka/data}"
CONF="${KAFKA_CONF:-/tmp/server.properties}"
CLUSTER_ID="${KAFKA_CLUSTER_ID:-aW5mcmFndWFyZC1rYWZrYQ}"

listeners="CLIENT://0.0.0.0:9092,INTERNAL://127.0.0.1:9094,CONTROLLER://127.0.0.1:9093"
advertised="CLIENT://${KAFKA_ADVERTISED},INTERNAL://127.0.0.1:9094"
protocols="CLIENT:SASL_SSL,INTERNAL:PLAINTEXT,CONTROLLER:PLAINTEXT"
if [ -n "${KAFKA_EXTERNAL_ADVERTISED:-}" ]; then
  listeners="${listeners},EXTERNAL://0.0.0.0:29092"
  advertised="${advertised},EXTERNAL://${KAFKA_EXTERNAL_ADVERTISED}"
  protocols="${protocols},EXTERNAL:SASL_SSL"
fi

cat > "$CONF" <<PROPS
process.roles=broker,controller
node.id=1
controller.quorum.voters=1@127.0.0.1:9093
controller.listener.names=CONTROLLER
listeners=${listeners}
advertised.listeners=${advertised}
listener.security.protocol.map=${protocols}
# Inter-broker and controller traffic stays on loopback inside this one container; every
# listener another machine can reach needs TLS and a SCRAM password.
inter.broker.listener.name=INTERNAL
sasl.enabled.mechanisms=SCRAM-SHA-512
listener.name.client.scram-sha-512.sasl.jaas.config=org.apache.kafka.common.security.scram.ScramLoginModule required;
listener.name.external.scram-sha-512.sasl.jaas.config=org.apache.kafka.common.security.scram.ScramLoginModule required;
ssl.keystore.type=PEM
ssl.keystore.location=${CERTS}/kafka.pem
ssl.enabled.protocols=TLSv1.3,TLSv1.2
authorizer.class.name=org.apache.kafka.metadata.authorizer.StandardAuthorizer
# admin runs kafka-init; ANONYMOUS is only ever the loopback INTERNAL/CONTROLLER listeners.
super.users=User:admin;User:ANONYMOUS
allow.everyone.if.no.acl.found=false
auto.create.topics.enable=false
log.dirs=${DATA}
num.partitions=6
offsets.topic.replication.factor=1
transaction.state.log.replication.factor=1
transaction.state.log.min.isr=1
group.initial.rebalance.delay.ms=0
PROPS

# SCRAM credentials live in the cluster metadata; --add-scram seeds them on first format.
set --
for user in $KAFKA_USERS; do
  var="KAFKA_PASSWORD_$(echo "$user" | tr '[:lower:]-' '[:upper:]_')"
  eval "password=\${$var:-}"
  [ -n "$password" ] || { echo "missing $var" >&2; exit 1; }
  set -- "$@" --add-scram "SCRAM-SHA-512=[name=${user},password=${password}]"
done
/opt/kafka/bin/kafka-storage.sh format --ignore-formatted -t "$CLUSTER_ID" -c "$CONF" "$@" >/dev/null
exec /opt/kafka/bin/kafka-server-start.sh "$CONF"
