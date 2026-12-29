"""
backend/.env.example is committed to a public repo, so it must never contain real secrets.
It should list every setting with an empty value; real values go in backend/.env (git-ignored).
"""
from pathlib import Path

EXAMPLE = Path(__file__).resolve().parents[1] / ".env.example"
SECRET_KEYS = {
    "SENTINEL_CLIENT_ID", "SENTINEL_CLIENT_SECRET",
    "COPERNICUS_CLIENT_ID", "COPERNICUS_CLIENT_SECRET",
    "JWT_SECRET", "SEED_USERS_PASSWORD", "DATABASE_URL",
}


def _settings() -> dict[str, str]:
    settings = {}
    for line in EXAMPLE.read_text().splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            key, value = line.split("=", 1)
            settings[key.strip()] = value.strip()
    return settings


def test_example_lists_the_settings():
    keys = set(_settings())
    assert {"SENTINEL_CLIENT_ID", "SENTINEL_CLIENT_SECRET", "JWT_SECRET", "DATABASE_URL"} <= keys


def test_example_has_no_secret_values():
    filled = [k for k, v in _settings().items() if k in SECRET_KEYS and v]
    assert filled == [], f"Secret values committed in .env.example: {filled}"
