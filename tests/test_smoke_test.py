from pathlib import Path

import yaml

from pgrx_builder.smoke_test import (
    SmokeTestError,
    build_chroot_test_script,
    install_rpms_in_chroot,
    run_smoke_test,
)

CONFIG_PATH = Path(__file__).resolve().parents[1] / "configs" / "postgresql_anonymizer.yaml"


def _anonymizer_config() -> dict:
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8"))


def test_build_chroot_test_script_contains_anonymizer_sql() -> None:
    config = _anonymizer_config()
    script = build_chroot_test_script(
        17,
        config["shared_preload_libraries"],
        config["smoke_test_sql"],
    )

    assert 'PG_BIN="/usr/pgsql-17/bin"' in script
    assert 'if [ ! -x "$PG_BIN/initdb" ]; then' in script
    assert "mktemp -d /tmp/pgrx-smoke-XXXXXX" in script
    assert 'chown postgres:postgres "$PGDATA"' in script
    assert ": > /tmp/pg-smoke.log" in script
    assert "chown postgres:postgres /tmp/pg-smoke.log" in script
    assert "trap cleanup EXIT" in script
    assert 'su -s /bin/bash - postgres -c "$PG_BIN/initdb --locale=C --encoding=UTF8 -D $PGDATA"' in script
    assert 'su -s /bin/bash - postgres -c "$PG_BIN/pg_ctl -D $PGDATA -m fast stop' in script
    assert "shared_preload_libraries = 'anon'" in script
    assert "ON_ERROR_STOP=1" in script
    assert "CREATE EXTENSION IF NOT EXISTS anon CASCADE;" in script
    assert "SELECT anon.init();" in script
    assert "SELECT anon.fake_first_name();" in script
    assert "SELECT anon.partial('abcdef', 1, '***', 1);" in script
    assert "SELECT anon.hash('secret');" in script
    assert 'su -s /bin/bash - postgres -c "$PG_BIN/pg_ctl -D $PGDATA -l /tmp/pg-smoke.log -o \'-k /tmp\' start"' in script
    assert 'su -s /bin/bash - postgres -c "$PG_BIN/psql -h /tmp -U postgres -a -v ON_ERROR_STOP=1"' in script


def test_build_chroot_test_script_omits_preload_when_empty() -> None:
    script = build_chroot_test_script(18, [], "SELECT 1;")
    assert "shared_preload_libraries" not in script
    assert 'PG_BIN="/usr/pgsql-18/bin"' in script
    assert "SELECT 1;" in script


def test_install_rpms_in_chroot_uses_no_clean_install(monkeypatch, tmp_path: Path) -> None:
    recorded: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, check=False, capture_output=True, text=True):
        recorded.append(list(cmd))
        return Result()

    monkeypatch.setattr("pgrx_builder.smoke_test.subprocess.run", fake_run)
    rpm = tmp_path / "postgresql_anonymizer_17-3.2.2-1.rpm"
    rpm.write_text("", encoding="utf-8")
    dbg_rpm = tmp_path / "postgresql_anonymizer_17-debuginfo-3.2.2-1.rpm"
    dbg_rpm.write_text("", encoding="utf-8")
    cfg = tmp_path / "chained.cfg"
    cfg.write_text("config_opts['root'] = 'test'\n", encoding="utf-8")

    cmd = install_rpms_in_chroot(cfg, 17, [rpm, dbg_rpm])

    assert recorded[0][0] == "mock"
    assert recorded[0][1:3] == ["-r", str(cfg.resolve())]
    assert "--no-clean" in cmd
    assert cmd.index("--no-clean") < cmd.index("--install")
    assert "postgresql17-server" in cmd
    assert "postgresql17" in cmd
    assert str(rpm) in cmd
    assert str(dbg_rpm) not in cmd
    assert cmd.index("postgresql17-server") == cmd.index("--install") + 1


def test_run_smoke_test_dry_run_does_not_invoke_mock(monkeypatch) -> None:
    def fail_run(*args, **kwargs):
        raise AssertionError("subprocess.run should not be called in dry-run")

    monkeypatch.setattr("pgrx_builder.smoke_test.subprocess.run", fail_run)
    script = run_smoke_test(
        "fedora-45.cfg",
        17,
        ["pkg.rpm"],
        ["anon"],
        "CREATE EXTENSION IF NOT EXISTS anon CASCADE; SELECT anon.init();",
        dry_run=True,
    )
    assert "initdb" in script
    assert "shared_preload_libraries = 'anon'" in script


def test_run_smoke_test_calls_install_then_chroot_and_writes_log(monkeypatch, tmp_path: Path) -> None:
    recorded: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = "SELECT anon.partial('abcdef', 1, '***', 1);\n partial \n---------\n a***f\n"
        stderr = ""

    def fake_run(cmd, check=False, capture_output=True, text=True):
        recorded.append(list(cmd))
        return Result()

    monkeypatch.setattr("pgrx_builder.smoke_test.subprocess.run", fake_run)
    rpm = tmp_path / "postgresql_anonymizer_17-3.2.2-1.x86_64.rpm"
    rpm.write_bytes(b"")
    cfg = tmp_path / "chained.cfg"
    cfg.write_text("include('base.cfg')\n", encoding="utf-8")
    smoke_log = tmp_path / "smoke-test.log"

    out = run_smoke_test(
        cfg,
        17,
        [rpm],
        ["anon"],
        "SELECT anon.init();",
        dry_run=False,
        output_log_path=smoke_log,
    )

    assert "a***f" in out
    assert smoke_log.is_file()
    assert "a***f" in smoke_log.read_text(encoding="utf-8")
    assert len(recorded) == 2
    install_cmd, chroot_cmd = recorded
    assert install_cmd[:7] == [
        "mock",
        "-r",
        str(cfg.resolve()),
        "--isolation",
        "simple",
        "--no-clean",
        "--install",
    ]
    assert install_cmd[7] == "postgresql17-server"
    assert install_cmd[8] == "postgresql17"
    assert str(rpm) in install_cmd
    assert chroot_cmd[:7] == [
        "mock",
        "-r",
        str(cfg.resolve()),
        "--isolation",
        "simple",
        "--chroot",
        "--",
    ]
    assert chroot_cmd[7:10] == ["/bin/bash", "-euc", chroot_cmd[9]]
    assert "initdb" in chroot_cmd[9]
    assert "SELECT anon.init();" in chroot_cmd[9]


def test_run_smoke_test_includes_postgres_log_on_failure(monkeypatch, tmp_path: Path) -> None:
    class Result:
        def __init__(self, returncode: int, stdout: str = "", stderr: str = "") -> None:
            self.returncode = returncode
            self.stdout = stdout
            self.stderr = stderr

    def fake_run(cmd, check=False, capture_output=True, text=True):
        if "--install" in cmd:
            return Result(0)
        if cmd[-2:] == ["cat", "/tmp/pg-smoke.log"]:
            return Result(0, stdout="FATAL:  could not load anon")
        return Result(1, stdout="pg_ctl: could not start server", stderr="bash failed")

    monkeypatch.setattr("pgrx_builder.smoke_test.subprocess.run", fake_run)
    rpm = tmp_path / "pkg.rpm"
    rpm.write_bytes(b"")
    cfg = tmp_path / "chained.cfg"
    cfg.write_text("", encoding="utf-8")

    try:
        run_smoke_test(cfg, 17, [rpm], ["anon"], "SELECT 1;")
        raise AssertionError("expected SmokeTestError")
    except SmokeTestError as exc:
        assert "pg_ctl: could not start server" in str(exc)
        assert "bash failed" in str(exc)
        assert "FATAL:  could not load anon" in str(exc)
        assert "/tmp/pg-smoke.log" in str(exc)
