"""Install extension RPMs in a mock chroot and run PostgreSQL smoke SQL."""

from __future__ import annotations

import subprocess
from pathlib import Path


class SmokeTestError(RuntimeError):
    """Raised when the mock chroot smoke test fails."""

    def __init__(self, message: str, log_text: str = "") -> None:
        super().__init__(message)
        self.log_text = log_text


def build_chroot_test_script(
    pg_version: int | str,
    shared_preload_libraries: list[str] | None,
    smoke_test_sql: str,
) -> str:
    """Return a self-contained bash script that runs inside the mock chroot."""
    pg_version = int(pg_version)
    libs = [str(item).strip() for item in (shared_preload_libraries or []) if str(item).strip()]
    sql = smoke_test_sql.strip()
    preload_lines = ""
    if libs:
        joined = ", ".join(libs)
        preload_lines = (
            f'printf \'%s\\n\' "shared_preload_libraries = \'{joined}\'" '
            f'>> "$PGDATA/postgresql.conf"\n'
        )

    return f"""\
set -euo pipefail
PG_BIN="/usr/pgsql-{pg_version}/bin"
if [ ! -x "$PG_BIN/initdb" ]; then
  echo "PostgreSQL {pg_version} server binaries ($PG_BIN/initdb) not found in chroot" >&2
  exit 1
fi
PGDATA=$(mktemp -d /tmp/pgrx-smoke-XXXXXX)
chown postgres:postgres "$PGDATA"
: > /tmp/pg-smoke.log
chown postgres:postgres /tmp/pg-smoke.log

cleanup() {{
  su -s /bin/bash - postgres -c "$PG_BIN/pg_ctl -D $PGDATA -m fast stop >/dev/null 2>&1 || true"
  rm -rf "$PGDATA"
}}
trap cleanup EXIT

su -s /bin/bash - postgres -c "$PG_BIN/initdb --locale=C --encoding=UTF8 -D $PGDATA"
{preload_lines}su -s /bin/bash - postgres -c "$PG_BIN/pg_ctl -D $PGDATA -l /tmp/pg-smoke.log -o '-k /tmp' start"
su -s /bin/bash - postgres -c "$PG_BIN/psql -h /tmp -U postgres -a -v ON_ERROR_STOP=1" <<'PGRX_SMOKE_SQL'
{sql}
PGRX_SMOKE_SQL
"""


def _runtime_rpms(rpm_paths: list[str | Path]) -> list[str]:
    selected = [
        str(Path(path))
        for path in rpm_paths
        if "-debuginfo-" not in Path(path).name and "-debugsource-" not in Path(path).name
    ]
    return selected or [str(Path(path)) for path in rpm_paths]


def install_rpms_in_chroot(
    mock_cfg: str | Path,
    pg_version: int | str,
    rpm_paths: list[str | Path],
) -> list[str]:
    """Install PostgreSQL server and extension RPMs into an existing mock root."""
    cmd = [
        "mock",
        "-r",
        str(Path(mock_cfg).resolve() if Path(mock_cfg).exists() else mock_cfg),
        "--isolation",
        "simple",
        "--no-clean",
        "--install",
        f"postgresql{int(pg_version)}-server",
        f"postgresql{int(pg_version)}",
        *_runtime_rpms(rpm_paths),
    ]
    _run(cmd)
    return cmd


def run_smoke_test(
    mock_cfg: str | Path,
    pg_version: int | str,
    rpm_paths: list[str | Path],
    shared_preload_libraries: list[str] | None,
    smoke_test_sql: str,
    dry_run: bool = False,
    output_log_path: str | Path | None = None,
) -> str:
    """Install RPMs in the mock root and run the generated SQL smoke script."""
    script = build_chroot_test_script(pg_version, shared_preload_libraries, smoke_test_sql)
    if dry_run:
        return script

    install_rpms_in_chroot(mock_cfg, pg_version, rpm_paths)
    chroot_cmd = [
        "mock",
        "-r",
        str(Path(mock_cfg).resolve() if Path(mock_cfg).exists() else mock_cfg),
        "--isolation",
        "simple",
        "--chroot",
        "--",
        "/bin/bash",
        "-euc",
        script,
    ]
    try:
        result = _run(chroot_cmd)
    except subprocess.CalledProcessError as exc:
        log_text = _read_pg_smoke_log(mock_cfg)
        parts: list[str] = []
        if exc.output and str(exc.output).strip():
            parts.append(f"--- stdout ---\n{str(exc.output).strip()}")
        if exc.stderr and str(exc.stderr).strip():
            parts.append(f"--- stderr ---\n{str(exc.stderr).strip()}")
        detail = "\n".join(parts) if parts else str(exc)
        message = f"Smoke test failed\n{detail}"
        if log_text:
            message = f"{message}\n--- /tmp/pg-smoke.log ---\n{log_text}"
        raise SmokeTestError(message, log_text=log_text) from exc

    stdout_text = (result.stdout or "").strip()
    if output_log_path is not None:
        out_file = Path(output_log_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)
        out_file.write_text(
            stdout_text + ("\n" if stdout_text else ""),
            encoding="utf-8",
        )
    return stdout_text


def _read_pg_smoke_log(mock_cfg: str | Path) -> str:
    result = subprocess.run(
        [
            "mock",
            "-r",
            str(Path(mock_cfg).resolve() if Path(mock_cfg).exists() else mock_cfg),
            "--isolation",
            "simple",
            "--chroot",
            "--",
            "cat",
            "/tmp/pg-smoke.log",
        ],
        check=False,
        capture_output=True,
        text=True,
    )
    return (result.stdout or result.stderr or "").strip()


def _run(cmd: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise subprocess.CalledProcessError(
            result.returncode,
            cmd,
            output=result.stdout,
            stderr=result.stderr,
        )
    return result
