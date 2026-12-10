#!/bin/sh
# Create topics and least-privilege ACLs as the admin user (ADR-019). Idempotent.
#
#   producer  writes raw telemetry (simulator, gNMI collector, dataset replay)
#   ingest    reads raw telemetry in its consumer group, writes the invalid-event topic
#   spark     reads raw telemetry with Spark's generated consumer groups
#
# Environment: KAFKA_BOOTSTRAP (kafka:9092), KAFKA_PASSWORD_ADMIN, KAFKA_CA (PEM file).
set -eu
: "${KAFKA_BOOTSTRAP:?}" "${KAFKA_PASSWORD_ADMIN:?}" "${KAFKA_CA:?}"
BIN=/opt/kafka/bin
RAW="${TOPIC_RAW:-fleet.telemetry.raw}"
INVALID="${TOPIC_INVALID:-fleet.events.invalid}"
GROUP="${INGEST_GROUP:-infraguard-ingest}"
ADMIN=/tmp/admin.properties

cat > "$ADMIN" <<PROPS
security.protocol=SASL_SSL
sasl.mechanism=SCRAM-SHA-512
sasl.jaas.config=org.apache.kafka.common.security.scram.ScramLoginModule required username="admin" password="${KAFKA_PASSWORD_ADMIN}";
ssl.truststore.type=PEM
ssl.truststore.location=${KAFKA_CA}
PROPS

i=0
until $BIN/kafka-broker-api-versions.sh --bootstrap-server "$KAFKA_BOOTSTRAP" \
    --command-config "$ADMIN" >/dev/null 2>&1; do
  i=$((i + 1)); [ $i -lt 60 ] || { echo "kafka not reachable" >&2; exit 1; }
  sleep 2
done

for t in "$RAW" "$INVALID"; do
  $BIN/kafka-topics.sh --bootstrap-server "$KAFKA_BOOTSTRAP" --command-config "$ADMIN" \
    --create --if-not-exists --topic "$t" --partitions "${PARTITIONS:-6}" --replication-factor 1
done

acl() { $BIN/kafka-acls.sh --bootstrap-server "$KAFKA_BOOTSTRAP" --command-config "$ADMIN" --add "$@" >/dev/null; }
acl --allow-principal User:producer --operation Write --operation Describe --topic "$RAW"
acl --allow-principal User:ingest --operation Read --operation Describe --topic "$RAW"
acl --allow-principal User:ingest --operation Read --group "$GROUP"
acl --allow-principal User:ingest --operation Write --operation Describe --topic "$INVALID"
acl --allow-principal User:spark --operation Read --operation Describe --topic "$RAW"
acl --allow-principal User:spark --operation Read --resource-pattern-type prefixed \
  --group spark-kafka-source-
echo "topics and ACLs ready"
