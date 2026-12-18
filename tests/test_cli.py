from parachute import cli, paths


def test_status_runs_and_creates_files(capsys):
    assert cli.main([]) == 0
    out = capsys.readouterr().out
    assert "wake mode" in out and "Stage 1" in out
    assert paths.config_file().exists()
    assert paths.log_file().exists()


def test_dry_run_flag(capsys):
    assert cli.main(["--dry-run", "status"]) == 0
    assert "dry run ON" in capsys.readouterr().out


def test_config_check_and_bad_config(capsys):
    assert cli.main(["config", "check"]) == 0
    paths.config_file().write_text('[listening]\nmode = "always"\n', encoding="utf-8")
    assert cli.main(["config", "check"]) == 2
    assert "Config problem" in capsys.readouterr().err
    assert cli.main(["config", "reset"]) == 0
    assert cli.main(["config", "check"]) == 0


def test_account_without_any_provider_explains(capsys):
    assert cli.main(["account"]) == 1
    out = capsys.readouterr().out
    assert "not signed in" in out and "OPENAI_API_KEY" in out


def test_account_with_api_key_fallback(capsys, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-1234567890")
    cli.main(["status"])  # creates config
    text = paths.config_file().read_text(encoding="utf-8").replace('model = ""', 'model = "gpt-test"')
    paths.config_file().write_text(text, encoding="utf-8")
    assert cli.main(["account"]) == 0
    out = capsys.readouterr().out
    assert "Using your OpenAI API key instead" in out and "sk-test" not in out


def test_signout_when_not_signed_in(capsys):
    assert cli.main(["signout"]) == 0
    assert "not signed in" in capsys.readouterr().out


def test_signin_plan_not_available_explains_fallback(capsys, monkeypatch):
    from parachute.auth import siwc

    def refuse(self, **kw):
        raise siwc.PlanNotAvailable("OpenAI refused the sign-in code (invalid_grant).")

    monkeypatch.setattr(siwc.ChatGPTAuth, "sign_in", refuse)
    assert cli.main(["signin", "--direct"]) == 1
    err = capsys.readouterr().err
    assert "not available for Parachute" in err and "apikey set" in err and "base_url" in err


def test_signin_plan_not_available_names_working_fallback(capsys, monkeypatch):
    from parachute.auth import siwc

    monkeypatch.setattr(siwc.ChatGPTAuth, "sign_in", lambda self, **kw: (_ for _ in ()).throw(siwc.PlanNotAvailable("x")))
    cli.main(["status"])
    text = paths.config_file().read_text(encoding="utf-8")
    text = text.replace('base_url = ""', 'base_url = "http://127.0.0.1:11434/v1"').replace('model = ""', 'model = "llama3.2"')
    paths.config_file().write_text(text, encoding="utf-8")
    assert cli.main(["signin", "--direct"]) == 1
    assert "will use this instead: Local server http://127.0.0.1:11434/v1, model llama3.2" in capsys.readouterr().err


def test_apikey_set_status_clear(capsys, monkeypatch):
    import getpass

    from parachute.auth import store

    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "sk-proj-abcdefghijklmnop1234")
    assert cli.main(["apikey", "set"]) == 0
    assert store.load_api_key() == "sk-proj-abcdefghijklmnop1234"
    assert not any(paths.config_file().parent.rglob("*key*"))
    assert cli.main(["apikey", "status"]) == 0
    out = capsys.readouterr().out
    assert "Credential Manager" in out and "...1234" in out and "abcdefgh" not in out

    cli.main(["status"])
    text = paths.config_file().read_text(encoding="utf-8").replace('model = ""', 'model = "gpt-test"')
    paths.config_file().write_text(text, encoding="utf-8")
    assert cli.main(["account"]) == 0
    assert "OpenAI API key from Windows Credential Manager, model gpt-test" in capsys.readouterr().out
    assert "abcdefgh" not in paths.log_file().read_text(encoding="utf-8")

    assert cli.main(["apikey", "clear"]) == 0
    assert store.load_api_key() == ""


def test_apikey_rejects_non_key(capsys, monkeypatch):
    import getpass

    monkeypatch.setattr(getpass, "getpass", lambda prompt="": "hunter2")
    assert cli.main(["apikey", "set"]) == 1
