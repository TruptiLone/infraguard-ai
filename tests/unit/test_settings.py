import pytest

from infraguard.common.settings import Settings


def test_defaults_are_local() -> None:
    settings = Settings(_env_file=None)
    assert settings.environment == "local"
    assert settings.kafka_bootstrap_servers == "localhost:9092"


def test_environment_variables_override_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("INFRAGUARD_KAFKA_BOOTSTRAP_SERVERS", "kafka:29092")
    monkeypatch.setenv("INFRAGUARD_ENVIRONMENT", "ci")
    settings = Settings(_env_file=None)
    assert settings.kafka_bootstrap_servers == "kafka:29092"
    assert settings.environment == "ci"
