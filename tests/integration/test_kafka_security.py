"""Kafka with TLS, SCRAM passwords and ACLs, started by the same scripts as compose and kind.

Each service connects as its own user and can do only its own job (ADR-019): the producer
cannot read telemetry, ingest cannot write it, wrong passwords, untrusted certificates and
plaintext clients get nothing.
"""

from __future__ import annotations

import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import psycopg
import pytest
from confluent_kafka import KafkaError, KafkaException, Producer
from confluent_kafka.admin import AdminClient
from testcontainers.core.container import DockerContainer
from testcontainers.core.waiting_utils import wait_for_logs

from infraguard.common.devcerts import issue, write
from infraguard.common.kafka import client_config
from infraguard.common.settings import Settings
from infraguard.simulator.__main__ import publish_to_kafka
from tests.integration.test_ingest_pipeline import (
    count,
    drain,
    make_consumer,
    make_service,
    sim_events,
)

pytestmark = pytest.mark.integration

ROOT = Path(__file__).resolve().parents[2]
RAW, INVALID, GROUP = "fleet.telemetry.raw", "fleet.events.invalid", "infraguard-ingest"
PASSWORDS = {
    "admin": "adminpw1",
    "producer": "producerpw1",
    "ingest": "ingestpw1",
    "spark": "sparkpw1",
}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


class SecureKafka:
    def __init__(self, bootstrap: str, ca: Path) -> None:
        self.bootstrap, self.ca = bootstrap, ca

    def settings(self, user: str, password: str | None = None, **kw: Any) -> Settings:
        base: dict[str, Any] = {
            "kafka_bootstrap_servers": self.bootstrap,
            "kafka_security_protocol": "SASL_SSL",
            "kafka_username": user,
            "kafka_password": password or PASSWORDS[user],
            "kafka_ca_file": str(self.ca),
            "ingest_group_id": GROUP,
        }
        return Settings(_env_file=None, **{**base, **kw})


@pytest.fixture(scope="module")
def secure_kafka(tmp_path_factory: pytest.TempPathFactory) -> Iterator[SecureKafka]:
    certs = tmp_path_factory.mktemp("certs")
    write(certs, issue(["localhost", "kafka"]))
    os.chmod(certs, 0o755)  # noqa: S103 - the broker runs as uid 1000
    port = free_port()
    env = {f"KAFKA_PASSWORD_{u.upper()}": p for u, p in PASSWORDS.items()}
    container = (
        DockerContainer("apache/kafka:3.9.1")
        .with_env("KAFKA_ADVERTISED", "localhost:9092")
        .with_env("KAFKA_EXTERNAL_ADVERTISED", f"localhost:{port}")
        .with_env("KAFKA_USERS", " ".join(PASSWORDS))
        .with_volume_mapping(str(ROOT / "deploy/k8s/base/kafka"), "/deploy", "ro")
        .with_volume_mapping(str(certs), "/etc/kafka/certs", "ro")
        .with_bind_ports(29092, port)
        .with_command("/deploy/start.sh")
        .with_kwargs(entrypoint="sh")
    )
    for k, v in env.items():
        container.with_env(k, v)
    with container:
        wait_for_logs(container, "Kafka Server started", timeout=90)
        code, out = container.get_wrapped_container().exec_run(
            ["sh", "/deploy/init.sh"],
            environment={
                "KAFKA_BOOTSTRAP": "localhost:9092",
                "KAFKA_PASSWORD_ADMIN": PASSWORDS["admin"],
                "KAFKA_CA": "/etc/kafka/certs/ca.pem",
            },
        )
        assert code == 0, out.decode()
        yield SecureKafka(f"localhost:{port}", certs / "ca.pem")


def topics_seen(config: dict[str, str]) -> set[str]:
    admin = AdminClient({**config, "socket.timeout.ms": 5000})
    return set(admin.list_topics(timeout=8).topics)


def test_each_service_does_its_own_job_end_to_end(
    secure_kafka: SecureKafka, migrated: Settings, conn: psycopg.Connection[Any]
) -> None:
    events = sim_events()
    publish_to_kafka(events, client_config(secure_kafka.settings("producer")), RAW)
    bad = Producer(client_config(secure_kafka.settings("producer")))
    bad.produce(RAW, value=b"{not json", key=b"leaf-01")
    assert bad.flush(10) == 0

    ingest = secure_kafka.settings("ingest")
    inserted = drain(make_service(ingest, conn, RAW, GROUP, INVALID), len(events) + 1)
    assert inserted == len(events) == count(conn, "SELECT count(*) FROM metrics")
    # ingest wrote the bad event to the invalid topic, which it is allowed to write.


def errors_from(producer: Producer, topic: str) -> list[KafkaError]:
    errors: list[KafkaError] = []
    producer.produce(topic, b"x", on_delivery=lambda err, msg: errors.append(err))
    producer.flush(15)
    return errors


def test_acls_keep_each_service_to_its_job(secure_kafka: SecureKafka) -> None:
    # ingest may not write telemetry: that would let a compromised consumer forge data.
    (err,) = errors_from(Producer(client_config(secure_kafka.settings("ingest"))), RAW)
    assert err.code() == KafkaError.TOPIC_AUTHORIZATION_FAILED
    # The producer may not read it, not even with ingest's group name.
    c = make_consumer(secure_kafka.settings("producer"), RAW, GROUP)
    try:
        msgs = c.consume(1, 10)
        assert msgs, "expected an authorization error"
        assert msgs[0].error().code() in (
            KafkaError.GROUP_AUTHORIZATION_FAILED,
            KafkaError.TOPIC_AUTHORIZATION_FAILED,
        )
    finally:
        c.close()
    # spark may read but not write.
    (err,) = errors_from(Producer(client_config(secure_kafka.settings("spark"))), RAW)
    assert err.code() == KafkaError.TOPIC_AUTHORIZATION_FAILED


def test_wrong_password_untrusted_ca_and_plaintext_get_nothing(
    secure_kafka: SecureKafka, tmp_path: Path
) -> None:
    good = client_config(secure_kafka.settings("ingest"))
    assert {RAW, INVALID} <= topics_seen(good)

    with pytest.raises(KafkaException):
        topics_seen(client_config(secure_kafka.settings("ingest", "wrong-password")))

    other = tmp_path / "other-ca.pem"
    other.write_bytes(issue(["localhost"]).ca_cert)
    with pytest.raises(KafkaException):  # a broker we cannot verify is never trusted
        topics_seen(client_config(secure_kafka.settings("ingest", kafka_ca_file=str(other))))

    with pytest.raises(KafkaException):
        topics_seen({"bootstrap.servers": secure_kafka.bootstrap})
