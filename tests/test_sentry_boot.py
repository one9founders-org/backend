import os
import subprocess
import sys
from pathlib import Path


def test_production_settings_boot_with_sentry_dsn():
    """Gunicorn imports config.settings before it can serve requests."""
    env = os.environ.copy()
    env.update(
        {
            "SECRET_KEY": "test-secret-key-for-sentry-boot",
            "DEBUG": "False",
            "SENTRY_DSN": "https://public@example.invalid/1",
            "DJANGO_SETTINGS_MODULE": "config.settings",
            "DATABASE_NAME": env.get("DATABASE_NAME", "test_one9founders"),
            "DATABASE_USER": env.get("DATABASE_USER", "one9testuser"),
            "DATABASE_PASSWORD": env.get("DATABASE_PASSWORD", "one9testpass"),
            "DATABASE_HOST": env.get("DATABASE_HOST", "localhost"),
            "DATABASE_PORT": env.get("DATABASE_PORT", "5432"),
        }
    )
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import django; django.setup(); print('booted')",
        ],
        cwd=Path(__file__).resolve().parents[1],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert "booted" in result.stdout
