"""Kafka client options from settings (ADR-019)."""

from __future__ import annotations

import pytest

from infraguard.common.kafka import client_config, spark_options
from infraguard.common.settings import Settings


def test_plaintext_is_just_the_bootstrap_servers() -> None:
    s = Settings(_env_file=None, kafka_bootstrap_servers="k:9092")
    assert client_config(s) == {"bootstrap.servers": "k:9092"}
    assert spark_options(s) == {"kafka.bootstrap.servers": "k:9092"}


def secure() -> Settings:
    return Settings(
        _env_file=None,
        kafka_bootstrap_servers="kafka:9092",
        kafka_security_protocol="SASL_SSL",
        kafka_username="ingest",
        kafka_password='s3cr"t',  # type: ignore[arg-type]
        kafka_ca_file="/certs/ca.pem",
    )


def test_sasl_ssl_for_librdkafka() -> None:
    assert client_config(secure()) == {
        "bootstrap.servers": "kafka:9092",
        "security.protocol": "SASL_SSL",
        "ssl.endpoint.identification.algorithm": "https",
        "ssl.ca.location": "/certs/ca.pem",
        "sasl.mechanism": "SCRAM-SHA-512",
        "sasl.username": "ingest",
        "sasl.password": 's3cr"t',
    }


def test_sasl_ssl_for_spark_quotes_the_jaas_password() -> None:
    opts = spark_options(secure())
    assert opts["kafka.ssl.truststore.type"] == "PEM"
    assert opts["kafka.sasl.jaas.config"] == (
        "org.apache.kafka.common.security.scram.ScramLoginModule required "
        'username="ingest" password="s3cr\\"t";'
    )


def test_sasl_without_credentials_is_refused() -> None:
    with pytest.raises(ValueError, match="SASL_SSL needs"):
        Settings(_env_file=None, kafka_security_protocol="SASL_SSL")
    with pytest.raises(ValueError, match="kafka_security_protocol"):
        Settings(_env_file=None, kafka_security_protocol="SASL_PLAINTEXT")  # type: ignore[arg-type]
    assert "s3cr" not in repr(secure())
