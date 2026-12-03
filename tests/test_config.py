from pathlib import Path

import pytest

from app.config import ConfigError, load_settings


def test_allowlist_strips_and_deduplicates_models(monkeypatch):
    monkeypatch.setenv("OPENAI_ALLOWED_MODELS", " gpt-5-mini , gpt-4o , gpt-5-mini ")

    assert load_settings().allowed_models == ("gpt-5-mini", "gpt-4o")


def test_default_model_must_be_allowed(monkeypatch):
    monkeypatch.setenv("OPENAI_ALLOWED_MODELS", "gpt-4o")
    monkeypatch.delenv("OPENAI_DEFAULT_MODEL", raising=False)

    with pytest.raises(ConfigError, match="OPENAI_DEFAULT_MODEL"):
        load_settings()


def test_empty_default_model_uses_gpt_5_mini(monkeypatch):
    monkeypatch.setenv("OPENAI_DEFAULT_MODEL", "")

    assert load_settings().default_model == "gpt-5-mini"


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "OPENAI_WEBHOOK_SECRET", "WRAPPER_API_KEY"])
def test_missing_secret_is_reported_without_its_value(monkeypatch, name):
    monkeypatch.delenv(name)

    with pytest.raises(ConfigError, match=name) as error:
        load_settings()

    assert "test-" not in str(error.value)


@pytest.mark.parametrize("value", ["redis:///0", "http://redis:6379/0"])
def test_invalid_redis_url_is_rejected(monkeypatch, value):
    monkeypatch.setenv("REDIS_URL", value)

    with pytest.raises(ConfigError, match="REDIS_URL"):
        load_settings()


def test_missing_redis_url_is_rejected(monkeypatch):
    monkeypatch.delenv("REDIS_URL")

    with pytest.raises(ConfigError, match="REDIS_URL"):
        load_settings()


@pytest.mark.parametrize("value", ["", "gpt-5-mini,", ",gpt-5-mini", "gpt-5-mini,,gpt-4o"])
def test_empty_or_malformed_allowlist_is_rejected(monkeypatch, value):
    monkeypatch.setenv("OPENAI_ALLOWED_MODELS", value)

    with pytest.raises(ConfigError, match="OPENAI_ALLOWED_MODELS"):
        load_settings()


@pytest.mark.parametrize(
    "name",
    [
        "OPENAI_TIMEOUT_SECONDS",
        "RATE_LIMIT_REQUESTS",
        "RATE_LIMIT_WINDOW_SECONDS",
        "JOB_TTL_SECONDS",
        "IDEMPOTENCY_TTL_SECONDS",
    ],
)
@pytest.mark.parametrize("value", ["0", "-1", "slow"])
def test_operational_settings_must_be_positive_integers(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=name):
        load_settings()


def test_settings_repr_hides_secrets(monkeypatch):
    redis_password = "redis-password-not-for-logs"
    monkeypatch.setenv("REDIS_URL", f"redis://:{redis_password}@localhost:6379/0")

    settings = load_settings()

    assert "test-openai-key" not in repr(settings)
    assert "test-webhook-secret" not in repr(settings)
    assert "test-wrapper-key" not in repr(settings)
    assert redis_password not in repr(settings)


@pytest.mark.parametrize("name", ["OPENAI_API_KEY", "OPENAI_WEBHOOK_SECRET", "WRAPPER_API_KEY"])
@pytest.mark.parametrize("value", ["replace-with-anything", " REPLACE-WITH-anything "])
def test_placeholder_secret_is_rejected_without_its_value(monkeypatch, name, value):
    monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match=f"{name} still has its .env.example placeholder value") as error:
        load_settings()

    assert "anything" not in str(error.value)


def env_example() -> dict[str, str]:
    values = {}
    for line in (Path(__file__).parents[1] / ".env.example").read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#"):
            name, _, value = line.partition("=")
            values[name] = value
    return values


def test_env_example_requires_replacing_only_the_external_secrets(monkeypatch):
    example = env_example()
    for name, value in example.items():
        monkeypatch.setenv(name, value)

    with pytest.raises(ConfigError, match="OPENAI_API_KEY"):
        load_settings()

    monkeypatch.setenv("OPENAI_API_KEY", "sk-real-key")
    with pytest.raises(ConfigError, match="OPENAI_WEBHOOK_SECRET"):
        load_settings()

    monkeypatch.setenv("OPENAI_WEBHOOK_SECRET", "whsec-real-secret")
    assert load_settings().wrapper_api_key == example["WRAPPER_API_KEY"]


@pytest.mark.parametrize("value", ["clé-secrète", "wrapper\tkey", "ключ"])
def test_wrapper_key_must_be_printable_ascii(monkeypatch, value):
    monkeypatch.setenv("WRAPPER_API_KEY", value)

    with pytest.raises(ConfigError, match="WRAPPER_API_KEY must contain only printable ASCII characters") as error:
        load_settings()

    assert value not in str(error.value)
