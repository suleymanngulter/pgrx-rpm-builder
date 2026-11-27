"""Command-line interface for pgrx-builder."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import click

from pgrx_builder import __version__
from pgrx_builder.mock_ops import binary_rpms_in
from pgrx_builder.pipeline import (
    PipelineError,
    execute_build,
    execute_prepare,
    load_config,
    run_pipeline,
)
from pgrx_builder.smoke_test import SmokeTestError, run_smoke_test

DOCTOR_TOOLS = (
    "mock",
    "cargo",
    "rpmbuild",
    "createrepo_c",
    "spectool",
    "rpmlint",
)


@click.group()
@click.version_option(version=__version__, prog_name="pgrx-builder")
def main() -> None:
    """Build reproducible RPMs for pgrx-based PostgreSQL extensions."""


@main.command()
def doctor() -> None:
    """Check that packaging tools are installed and print their versions."""
    missing: list[str] = []

    for tool in DOCTOR_TOOLS:
        path = shutil.which(tool)
        if path is None:
            click.echo(f"{tool}: MISSING")
            missing.append(tool)
            continue

        version = _tool_version(tool)
        click.echo(f"{tool}: {version} ({path})")

    if missing:
        click.echo()
        click.echo("Missing tools: " + ", ".join(missing), err=True)
        raise SystemExit(1)

    click.echo()
    click.echo("All required tools are available.")


@main.command()
@click.option(
    "--config",
    "config_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Declarative extension YAML (see configs/).",
)
@click.option(
    "--outdir",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Directory for the vendor tarball and build-meta.json.",
)
def prepare(config_path: Path, outdir: Path) -> None:
    """Fetch sources, repair the lockfile, vendor crates, and audit licenses."""
    try:
        meta = execute_prepare(config_path, outdir)
    except PipelineError as exc:
        raise click.ClickException(str(exc)) from exc
    click.echo(f"pgrx {meta['pgrx_version']} ({meta['cargo_pgrx_pkg']})")
    click.echo(f"License: {meta['spdx_license']}")


@main.command()
@click.option(
    "--config",
    "config_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--meta",
    "meta_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="build-meta.json produced by `pgrx-builder prepare`.",
)
@click.option("--distro", required=True, help="Target distro key, e.g. fedora-45.")
@click.option("--pg", "pg_version", required=True, type=int, help="PostgreSQL major version.")
@click.option(
    "--workdir",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
    help="Working directory for specs, sources, localrepo, and mock results.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Render spec files and the chained mock cfg, then exit.",
)
@click.option(
    "--smoke-test/--no-smoke-test",
    default=True,
    show_default=True,
    help="After a successful build and rpmlint, run CREATE EXTENSION SQL in mock.",
)
def build(
    config_path: Path,
    meta_path: Path,
    distro: str,
    pg_version: int,
    workdir: Path,
    dry_run: bool,
    smoke_test: bool,
) -> None:
    """Build cargo-pgrxNNN (if needed) then the extension RPM via chained mock."""
    try:
        execute_build(
            config_path,
            meta_path,
            distro,
            pg_version,
            workdir,
            dry_run=dry_run,
            smoke_test=smoke_test,
            validate=True,
        )
    except (PipelineError, SmokeTestError) as exc:
        raise click.ClickException(str(exc)) from exc


@main.command(name="test")
@click.option(
    "--config",
    "config_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--mock-cfg",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
    help="Mock configuration used for the build chroot (usually the chained cfg).",
)
@click.option("--pg", "pg_version", required=True, type=int, help="PostgreSQL major version.")
@click.option(
    "--rpm-dir",
    required=True,
    type=click.Path(exists=True, file_okay=False, path_type=Path),
    help="Directory containing the built extension RPMs.",
)
@click.option(
    "--dry-run",
    is_flag=True,
    help="Print the chroot bash script without invoking mock.",
)
def test_cmd(
    config_path: Path,
    mock_cfg: Path,
    pg_version: int,
    rpm_dir: Path,
    dry_run: bool,
) -> None:
    """Install built RPMs in mock and run CREATE EXTENSION smoke SQL."""
    try:
        config = load_config(config_path)
    except PipelineError as exc:
        raise click.ClickException(str(exc)) from exc
    rpms = binary_rpms_in(rpm_dir)
    if not rpms and not dry_run:
        raise click.ClickException(f"No binary RPMs found in {rpm_dir}")
    try:
        output = run_smoke_test(
            mock_cfg,
            pg_version,
            rpms,
            list(config.get("shared_preload_libraries") or []),
            str(config.get("smoke_test_sql") or "SELECT 1;"),
            dry_run=dry_run,
        )
    except SmokeTestError as exc:
        raise click.ClickException(str(exc)) from exc
    if dry_run:
        click.echo(output)
        return
    if output:
        click.echo(output)
    click.echo("Smoke test passed.")


@main.command()
@click.option(
    "--config",
    "config_path",
    required=True,
    type=click.Path(exists=True, dir_okay=False, path_type=Path),
)
@click.option(
    "--workdir",
    required=True,
    type=click.Path(file_okay=False, path_type=Path),
)
@click.option(
    "--distros",
    default=None,
    help="Comma-separated distro keys overriding the YAML matrix.",
)
@click.option(
    "--pg",
    "pg_versions",
    default=None,
    help="Comma-separated PostgreSQL majors overriding the YAML matrix.",
)
@click.option(
    "--smoke-test/--no-smoke-test",
    default=True,
    show_default=True,
)
@click.option("--dry-run", is_flag=True)
def pipeline(
    config_path: Path,
    workdir: Path,
    distros: str | None,
    pg_versions: str | None,
    smoke_test: bool,
    dry_run: bool,
) -> None:
    """Prepare once, then build/smoke every distro × PostgreSQL combination."""
    distro_list = _split_csv(distros)
    pg_list = [int(item) for item in _split_csv(pg_versions)] if pg_versions else None
    try:
        summary = run_pipeline(
            config_path,
            workdir,
            distros=distro_list,
            pg_versions=pg_list,
            smoke_test=smoke_test,
            dry_run=dry_run,
        )
    except PipelineError as exc:
        raise click.ClickException(str(exc)) from exc
    if summary["failed"]:
        raise SystemExit(1)


def _split_csv(value: str | None) -> list[str] | None:
    if value is None or not value.strip():
        return None
    return [item.strip() for item in value.split(",") if item.strip()]


def _tool_version(tool: str) -> str:
    for args in ((tool, "--version"), (tool, "-V"), (tool, "-version")):
        try:
            result = subprocess.run(
                args,
                check=False,
                capture_output=True,
                text=True,
            )
        except OSError:
            continue

        output = (result.stdout or result.stderr).strip()
        if result.returncode == 0 and output:
            return output.splitlines()[0]

    return "installed (version unknown)"


if __name__ == "__main__":
    main()
