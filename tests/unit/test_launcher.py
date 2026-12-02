"""Local launch configuration is initialized privately and remains stable on restart."""

import runpy
import stat
from pathlib import Path

from sqlalchemy.engine import make_url


def test_first_launch_creates_private_config_and_separates_admin_connection(tmp_path, monkeypatch):
    root = Path(__file__).resolve().parents[2]
    monkeypatch.delenv("MIGRATION_DATABASE_URL", raising=False)
    (tmp_path / ".env.example").write_text((root / ".env.example").read_text())
    module = runpy.run_path(str(root / "scripts/start.py"))
    configure = module["configure"]
    monkeypatch.setitem(configure.__globals__, "ROOT", tmp_path)
    settings, admin = configure()
    assert stat.S_IMODE((tmp_path / ".env").stat().st_mode) == 0o600
    assert len(settings.operator_api_token.get_secret_value()) >= 32
    assert make_url(settings.database_url.get_secret_value()).username == "decisionflow_app"
    assert make_url(admin["DATABASE_URL"]).username == "decisionflow"
    previous = (tmp_path / ".env").read_text()
    settings_again, _ = configure()
    assert settings_again.operator_api_token == settings.operator_api_token
    assert (tmp_path / ".env").read_text() == previous
