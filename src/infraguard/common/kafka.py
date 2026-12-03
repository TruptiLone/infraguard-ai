"""Kafka client configuration shared by every producer and consumer (ADR-019).

One function turns the settings into librdkafka options, so no service can forget TLS
or connect with a different identity than the one its deployment gives it.
"""

from __future__ import annotations

from infraguard.common.settings import Settings

# Java client class for Spark's Kafka source, per SASL mechanism.
_JAAS_MODULE = {
    "PLAIN": "org.apache.kafka.common.security.plain.PlainLoginModule",
    "SCRAM-SHA-256": "org.apache.kafka.common.security.scram.ScramLoginModule",
    "SCRAM-SHA-512": "org.apache.kafka.common.security.scram.ScramLoginModule",
}


def client_config(settings: Settings) -> dict[str, str]:
    """librdkafka (confluent-kafka) options: bootstrap servers plus TLS and SASL if enabled."""
    cfg = {"bootstrap.servers": settings.kafka_bootstrap_servers}
    protocol = settings.kafka_security_protocol
    if protocol == "PLAINTEXT":
        return cfg
    cfg["security.protocol"] = protocol
    cfg["ssl.endpoint.identification.algorithm"] = "https"  # check the broker's name
    if settings.kafka_ca_file:
        cfg["ssl.ca.location"] = settings.kafka_ca_file
    if protocol == "SASL_SSL":
        cfg["sasl.mechanism"] = settings.kafka_sasl_mechanism
        cfg["sasl.username"] = settings.kafka_username or ""
        cfg["sasl.password"] = settings.kafka_password.get_secret_value()
    return cfg


def spark_options(settings: Settings) -> dict[str, str]:
    """The same identity for Spark's Java Kafka client (``kafka.``-prefixed source options)."""
    opts = {"kafka.bootstrap.servers": settings.kafka_bootstrap_servers}
    protocol = settings.kafka_security_protocol
    if protocol == "PLAINTEXT":
        return opts
    opts["kafka.security.protocol"] = protocol
    if settings.kafka_ca_file:
        opts["kafka.ssl.truststore.type"] = "PEM"
        opts["kafka.ssl.truststore.location"] = settings.kafka_ca_file
    if protocol == "SASL_SSL":
        mechanism = settings.kafka_sasl_mechanism
        user = _jaas_quote(settings.kafka_username or "")
        password = _jaas_quote(settings.kafka_password.get_secret_value())
        opts["kafka.sasl.mechanism"] = mechanism
        opts["kafka.sasl.jaas.config"] = (
            f'{_JAAS_MODULE[mechanism]} required username="{user}" password="{password}";'
        )
    return opts


def _jaas_quote(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')
