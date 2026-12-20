import pytest
from pydantic import ValidationError

from app.core.config import Settings


def test_cors_origins_are_parsed_from_comma_separated_string():
    settings = Settings(
        _env_file=None,
        database_url="sqlite:///:memory:",
        cors_origins="http://localhost:5173, https://demo.example.com",
    )

    assert settings.cors_origin_list == [
        "http://localhost:5173",
        "https://demo.example.com",
    ]


@pytest.mark.parametrize(
    "overrides",
    [
        {"llm_temperature": 3.0},
        {"llm_max_tokens": 0},
        {"llm_timeout_seconds": 0},
    ],
)
def test_llm_settings_reject_out_of_range_values(overrides: dict):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **overrides)
