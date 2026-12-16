from __future__ import annotations

import os

from algotrade import __main__


def test_main_loads_env_file_before_login(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    config_path.write_text('mode = "paper"\n', encoding="utf-8")
    (tmp_path / ".env").write_text(
        "KITE_API_KEY=example-key\nKITE_API_SECRET=example-secret\n",
        encoding="utf-8",
    )
    monkeypatch.delenv("KITE_API_KEY", raising=False)
    monkeypatch.delenv("KITE_API_SECRET", raising=False)
    observed = {}

    def fake_login(_cfg):
        observed["api_key"] = os.environ.get("KITE_API_KEY")
        observed["api_secret"] = os.environ.get("KITE_API_SECRET")

    monkeypatch.setattr(__main__, "_login", fake_login)

    __main__.main(["login", "--config", str(config_path)])

    assert observed == {"api_key": "example-key", "api_secret": "example-secret"}


def test_process_environment_overrides_env_file(tmp_path, monkeypatch):
    config_path = tmp_path / "config.toml"
    config_path.write_text('mode = "paper"\n', encoding="utf-8")
    (tmp_path / ".env").write_text("KITE_API_KEY=dotenv-key\n", encoding="utf-8")
    monkeypatch.setenv("KITE_API_KEY", "process-key")
    observed = {}

    monkeypatch.setattr(
        __main__, "_login", lambda _cfg: observed.setdefault("api_key", os.environ.get("KITE_API_KEY"))
    )

    __main__.main(["login", "--config", str(config_path)])

    assert observed["api_key"] == "process-key"