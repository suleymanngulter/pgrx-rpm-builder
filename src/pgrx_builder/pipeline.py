"""End-to-end prepare → matrix build/smoke pipeline with MSRV gating."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import tarfile
import tempfile
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import yaml

from pgrx_builder.cargo_ops import (
    analyze_crate,
    audit_licenses,
    create_vendor_tarball,
    resolve_effective_msrv,
)
from pgrx_builder.mock_ops import (
    MockError,
    RpmlintError,
    build_srpm,
    ensure_localrepo,
    find_cached_rpms,
    generate_chained_mock_cfg,
    run_mock_rebuild,
    run_rpmlint_filtered,
)
from pgrx_builder.smoke_test import SmokeTestError, run_smoke_test
from pgrx_builder.spec_gen import render_cargo_pgrx_spec, render_extension_spec, templates_dir

DISTRO_RUST_VERSIONS: dict[str, str] = {
    "fedora-43": "1.98",
    "fedora-44": "1.98",
    "fedora-45": "1.98",
    "al2023": "1.98",
    "sles-16": "1.98",
    "el8": "1.88",
    "el9": "1.92",
    "el10": "1.92",
    "sles-15": "1.77",
}

PrepareFn = Callable[[Path, Path], dict[str, Any]]
BuildFn = Callable[..., None]


class PipelineError(RuntimeError):
    """Raised when a pipeline or build step cannot continue."""


@dataclass(frozen=True)
class MsrvDecision:
    distro: str
    distro_rust: str | None
    msrv: str
    skipped: bool
    reason: str | None

    @property
    def status(self) -> str:
        if self.skipped:
            return self.reason or "skipped (MSRV)"
        return "ok"


def parse_rust_version(value: str) -> tuple[int, ...]:
    parts = [int(part) for part in re.findall(r"\d+", str(value))]
    if not parts:
        raise PipelineError(f"Cannot parse Rust version: {value!r}")
    return tuple(parts)


def check_distro_msrv(distro: str, msrv: str) -> MsrvDecision:
    """Return whether ``distro`` ships a Rust new enough for ``msrv``."""
    msrv_text = str(msrv).strip()
    distro_rust = DISTRO_RUST_VERSIONS.get(distro)
    if distro_rust is None:
        return MsrvDecision(
            distro=distro,
            distro_rust=None,
            msrv=msrv_text,
            skipped=True,
            reason="skipped (unknown distro)",
        )
    if parse_rust_version(distro_rust) < parse_rust_version(msrv_text):
        return MsrvDecision(
            distro=distro,
            distro_rust=distro_rust,
            msrv=msrv_text,
            skipped=True,
            reason="skipped (MSRV)",
        )
    return MsrvDecision(
        distro=distro,
        distro_rust=distro_rust,
        msrv=msrv_text,
        skipped=False,
        reason=None,
    )


def load_config(config_path: str | Path) -> dict[str, Any]:
    config_path = Path(config_path)
    data = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    if not isinstance(data, dict):
        raise PipelineError(f"Config {config_path} must be a mapping")
    for key in ("name", "version"):
        if key not in data:
            raise PipelineError(f"Config missing required key: {key}")
    if not data.get("source_url") and not data.get("local_source"):
        raise PipelineError("Config needs source_url or local_source")
    return data


def detect_license_files(source_dir: str | Path) -> list[str]:
    """Return sorted license filenames (LICENSE* / COPYING*, case-insensitive) at source root."""
    root = Path(source_dir)
    if not root.is_dir():
        return []
    return sorted(
        entry.name
        for entry in root.iterdir()
        if entry.is_file() and entry.name.lower().startswith(("license", "copying"))
    )


def execute_prepare(config_path: str | Path, outdir: str | Path) -> dict[str, Any]:
    """Download sources, vendor crates, audit licenses, write build-meta.json."""
    config_path = Path(config_path)
    outdir = Path(outdir)
    config = load_config(config_path)
    name = str(config["name"])
    version = str(config["version"])
    outdir.mkdir(parents=True, exist_ok=True)

    with tempfile.TemporaryDirectory(prefix="pgrx-builder-") as tmp:
        source_dir = materialize_source(config, Path(tmp))
        print(f"Analyzing crate in {source_dir}")
        analysis = analyze_crate(source_dir)
        if analysis.lockfile_patched:
            print(f"Patched Cargo.lock package version {analysis.name} -> {analysis.version}")

        vendor_name = f"{name}-{version}-vendor.tar.xz"
        vendor_path = outdir / vendor_name
        print(f"Creating vendor tarball {vendor_path}")
        create_vendor_tarball(
            source_dir,
            vendor_path,
            locked=not analysis.lockfile_patched,
        )
        print("Auditing licenses (offline cargo tree)")
        licenses = audit_licenses(source_dir)
        license_files = detect_license_files(source_dir)
        effective_msrv = resolve_effective_msrv(
            source_dir,
            crate_msrv=analysis.msrv,
            pgrx_version=analysis.pgrx_version,
        )

    meta = {
        "name": name,
        "crate_name": analysis.name,
        "version": version,
        "pgrx_version": analysis.pgrx_version,
        "pgrx_series": analysis.pgrx_series,
        "cargo_pgrx_pkg": analysis.cargo_pgrx_pkg,
        "msrv": effective_msrv,
        "spdx_license": licenses.spdx_license,
        "license_breakdown": licenses.license_breakdown,
        "license_files": license_files,
        "lockfile_patched": analysis.lockfile_patched,
        "vendor_tarball": vendor_name,
        "spec_license_comment": licenses.spec_comment,
    }
    meta_path = outdir / "build-meta.json"
    meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"Wrote {meta_path}")
    return meta


def execute_build(
    config_path: str | Path,
    meta_path: str | Path,
    distro: str,
    pg_version: int,
    workdir: str | Path,
    dry_run: bool = False,
    smoke_test: bool = True,
    validate: bool = True,
    shared_localrepo: str | Path | None = None,
) -> None:
    """Build cargo-pgrxNNN (if needed) then the extension RPM for one pair."""
    config_path = Path(config_path)
    meta_path = Path(meta_path)
    workdir = Path(workdir)
    config = load_config(config_path)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    if validate:
        validate_build_request(config, distro, pg_version)

    workdir.mkdir(parents=True, exist_ok=True)
    specs_dir = workdir / "specs"
    sources_dir = workdir / "sources"
    srpms_dir = workdir / "srpms"
    localrepo_dir = Path(shared_localrepo) if shared_localrepo else workdir / "localrepo"
    mock_cfg_dir = workdir / "mock-cfgs"
    results_dir = workdir / "results"
    for path in (specs_dir, sources_dir, srpms_dir, localrepo_dir, mock_cfg_dir, results_dir):
        path.mkdir(parents=True, exist_ok=True)

    cargo_spec = render_cargo_pgrx_spec(meta, specs_dir / f"{meta['cargo_pgrx_pkg']}.spec")
    ext_spec = render_extension_spec(
        config,
        meta,
        pg_version,
        specs_dir / f"{config['name']}_{pg_version}.spec",
    )
    print(f"Wrote {cargo_spec}")
    print(f"Wrote {ext_spec}")

    base_cfg = resolve_base_mock_cfg(distro)
    root_name = f"{config['name']}-{distro}-pg{pg_version}"
    chained_cfg = generate_chained_mock_cfg(
        base_cfg,
        localrepo_dir,
        root_name,
        mock_cfg_dir / f"{root_name}.cfg",
    )
    print(f"Wrote {chained_cfg}")

    if dry_run:
        print("Dry run: specs and mock cfg written, stopping.")
        return

    cargo_rpms = find_cached_rpms(localrepo_dir, str(meta["cargo_pgrx_pkg"]), str(meta["pgrx_version"]))
    if not cargo_rpms:
        print(f"{meta['cargo_pgrx_pkg']} not in localrepo; building it first")
        cargo_audit = prepare_cargo_pgrx_sources(meta, sources_dir, workdir)
        if cargo_audit is not None:
            cargo_meta = {
                **meta,
                "cargo_pgrx_spdx_license": cargo_audit.spdx_license,
                "cargo_pgrx_spec_license_comment": cargo_audit.spec_comment,
            }
            cargo_spec = render_cargo_pgrx_spec(cargo_meta, cargo_spec)
        cargo_srpm = build_srpm(cargo_spec, sources_dir, srpms_dir)
        cargo_rpms = run_mock_rebuild(base_cfg, cargo_srpm, results_dir / meta["cargo_pgrx_pkg"])
        try:
            run_rpmlint_filtered(cargo_rpms)
        except RpmlintError as exc:
            raise PipelineError(str(exc)) from exc
        ensure_localrepo(cargo_rpms, localrepo_dir)
    else:
        print(f"Using cached {meta['cargo_pgrx_pkg']} from {localrepo_dir}")
        ensure_localrepo(cargo_rpms, localrepo_dir)

    prepare_extension_sources(config, meta, meta_path.parent, sources_dir)
    ext_srpm = build_srpm(ext_spec, sources_dir, srpms_dir)
    ext_rpms = run_mock_rebuild(chained_cfg, ext_srpm, results_dir / f"{config['name']}-pg{pg_version}")
    try:
        run_rpmlint_filtered(ext_rpms)
    except RpmlintError as exc:
        raise PipelineError(str(exc)) from exc
    print("Built RPMs:")
    for rpm in ext_rpms:
        print(f"  {rpm}")

    if smoke_test:
        print("Running smoke test in mock chroot")
        try:
            run_smoke_test(
                chained_cfg,
                pg_version,
                ext_rpms,
                list(config.get("shared_preload_libraries") or []),
                str(config.get("smoke_test_sql") or "SELECT 1;"),
                dry_run=False,
            )
        except SmokeTestError as exc:
            raise PipelineError(str(exc)) from exc
        print("Smoke test passed.")


def run_pipeline(
    config_path: str | Path,
    workdir: str | Path,
    distros: list[str] | None = None,
    pg_versions: list[int] | None = None,
    smoke_test: bool = True,
    dry_run: bool = False,
    prepare_fn: PrepareFn | None = None,
    build_fn: BuildFn | None = None,
) -> dict[str, Any]:
    """Run prepare once, then build/smoke each distro × PostgreSQL pair."""
    config_path = Path(config_path)
    workdir = Path(workdir)
    workdir.mkdir(parents=True, exist_ok=True)
    config = load_config(config_path)

    selected_distros = list(distros) if distros else [str(item) for item in config.get("distros") or []]
    selected_pgs = (
        [int(item) for item in pg_versions]
        if pg_versions
        else [int(item) for item in config.get("pg_versions") or []]
    )
    if not selected_distros or not selected_pgs:
        raise PipelineError("No distros or pg_versions selected for the pipeline")

    prepare_dir = workdir / "prepare"
    prepare = prepare_fn or execute_prepare
    build = build_fn or execute_build
    meta = prepare(config_path, prepare_dir)
    meta_path = prepare_dir / "build-meta.json"
    if not meta_path.is_file():
        meta_path.write_text(json.dumps(meta, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    msrv = str(meta.get("msrv") or _default_msrv(meta))
    results: list[dict[str, Any]] = []
    for distro in selected_distros:
        decision = check_distro_msrv(distro, msrv)
        for pg_version in selected_pgs:
            cell_dir = workdir / f"{distro}-pg{pg_version}"
            record: dict[str, Any] = {
                "distro": distro,
                "pg": pg_version,
                "distro_rust": decision.distro_rust,
                "msrv": msrv,
                "workdir": str(cell_dir),
            }
            if decision.skipped:
                record["status"] = "skipped"
                record["reason"] = decision.reason
                print(f"{distro} pg{pg_version}: {decision.reason}")
                results.append(record)
                continue
            try:
                distro_repo = workdir / "localrepo" / distro
                distro_repo.mkdir(parents=True, exist_ok=True)
                build(
                    config_path,
                    meta_path,
                    distro,
                    pg_version,
                    cell_dir,
                    dry_run=dry_run,
                    smoke_test=smoke_test and not dry_run,
                    validate=False,
                    shared_localrepo=distro_repo,
                )
                record["status"] = "passed"
                print(f"{distro} pg{pg_version}: passed")
            except (
                PipelineError,
                RpmlintError,
                SmokeTestError,
                MockError,
                OSError,
                subprocess.CalledProcessError,
            ) as exc:
                record["status"] = "failed"
                record["reason"] = str(exc)
                print(f"{distro} pg{pg_version}: failed: {exc}")
            results.append(record)

    summary = {
        "config": str(config_path),
        "msrv": msrv,
        "dry_run": dry_run,
        "smoke_test": smoke_test and not dry_run,
        "results": results,
        "passed": sum(1 for item in results if item["status"] == "passed"),
        "failed": sum(1 for item in results if item["status"] == "failed"),
        "skipped": sum(1 for item in results if item["status"] == "skipped"),
    }
    summary_path = workdir / "summary.json"
    summary_path.write_text(json.dumps(summary, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print()
    print(_format_summary_table(summary))
    print(f"Wrote {summary_path}")
    return summary


def validate_build_request(config: dict[str, Any], distro: str, pg_version: int) -> None:
    distros = [str(item) for item in config.get("distros") or []]
    pgs = [int(item) for item in config.get("pg_versions") or []]
    if distros and distro not in distros:
        raise PipelineError(f"distro {distro!r} not in config distros: {distros}")
    if pgs and pg_version not in pgs:
        raise PipelineError(f"pg {pg_version} not in config pg_versions: {pgs}")


def resolve_base_mock_cfg(distro: str) -> Path:
    project = templates_dir().parent
    cfg = project / "mock-configs" / f"{distro}.cfg"
    if cfg.is_file():
        return cfg
    raise PipelineError(f"No mock config for {distro}; expected {cfg}")


def extension_short_name(crate_name: str) -> str:
    name = crate_name
    if name.startswith("postgresql_"):
        name = name[len("postgresql_") :]
    return name.replace("_", "-")


def materialize_source(config: dict[str, Any], tmp: Path) -> Path:
    local_source = config.get("local_source")
    if local_source:
        src = Path(str(local_source)).expanduser().resolve()
        if not src.exists():
            raise PipelineError(f"local_source not found: {src}")
        if src.is_dir():
            dest = tmp / src.name
            shutil.copytree(src, dest, symlinks=True)
            return find_crate_root(dest)
        archive = src
    else:
        archive = download_url(str(config["source_url"]), tmp)
    return find_crate_root(extract_archive(archive, tmp / "src"))


def _default_msrv(meta: dict[str, Any]) -> str:
    series = str(meta.get("pgrx_series") or "")
    parts = [int(p) for p in re.findall(r"\d+", series)]
    if len(parts) >= 2 and (parts[0], parts[1]) >= (0, 19):
        return "1.96"
    return "1.85"


def prepare_cargo_pgrx_sources(
    meta: dict[str, Any],
    sources_dir: Path,
    workdir: Path,
):
    version = str(meta["pgrx_version"])
    crate_path = sources_dir / f"cargo-pgrx-{version}.crate"
    if not crate_path.is_file():
        url = f"https://static.crates.io/crates/cargo-pgrx/cargo-pgrx-{version}.crate"
        crate_path = download_url(url, sources_dir)
    license_path = sources_dir / f"cargo-pgrx-{version}-LICENSE"
    if not license_path.is_file():
        license_url = f"https://raw.githubusercontent.com/pgcentralfoundation/pgrx/v{version}/LICENSE"
        downloaded = download_url(license_url, sources_dir)
        if downloaded.resolve() != license_path.resolve():
            shutil.copy2(downloaded, license_path)
    vendor_path = sources_dir / f"cargo-pgrx-{version}-vendor.tar.xz"
    extracted = extract_archive(crate_path, workdir / "src" / f"cargo-pgrx-{version}")
    crate_root = find_crate_root(extracted)
    if not vendor_path.is_file():
        try:
            create_vendor_tarball(crate_root, vendor_path, locked=True)
        except subprocess.CalledProcessError:
            create_vendor_tarball(crate_root, vendor_path, locked=False)
    elif not (crate_root / "vendor").is_dir():
        extract_archive(vendor_path, crate_root)
    return audit_licenses(crate_root)


def prepare_extension_sources(
    config: dict[str, Any],
    meta: dict[str, Any],
    meta_dir: Path,
    sources_dir: Path,
) -> None:
    source_url = str(config.get("source_url") or "")
    if source_url:
        filename = source_url.rsplit("/", 1)[-1]
        dest = sources_dir / filename
        if not dest.is_file():
            local = config.get("local_source")
            if local and Path(str(local)).is_file():
                shutil.copy2(local, dest)
            else:
                download_url(source_url, sources_dir)
    vendor_name = str(meta["vendor_tarball"])
    vendor_src = meta_dir / vendor_name
    if not vendor_src.is_file():
        raise PipelineError(f"Vendor tarball not found: {vendor_src}")
    shutil.copy2(vendor_src, sources_dir / vendor_name)


def download_url(url: str, dest_dir: Path) -> Path:
    filename = url.rsplit("/", 1)[-1] or "source.tar.gz"
    dest = dest_dir / filename
    print(f"Downloading {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "pgrx-builder"})
    with urllib.request.urlopen(request) as response, dest.open("wb") as fh:
        shutil.copyfileobj(response, fh)
    return dest


def extract_archive(archive: Path, dest_dir: Path) -> Path:
    dest_dir.mkdir(parents=True, exist_ok=True)
    if tarfile.is_tarfile(archive):
        with tarfile.open(archive) as tar:
            try:
                tar.extractall(dest_dir, filter="data")
            except TypeError:
                tar.extractall(dest_dir)
        return dest_dir
    raise PipelineError(f"Unsupported archive format: {archive}")


def find_crate_root(path: Path) -> Path:
    if (path / "Cargo.toml").is_file():
        return path
    children = [child for child in path.iterdir() if child.is_dir()]
    if len(children) == 1 and (children[0] / "Cargo.toml").is_file():
        return children[0]
    matches = list(path.rglob("Cargo.toml"))
    if len(matches) == 1:
        return matches[0].parent
    raise PipelineError(f"Could not find a unique Cargo.toml under {path}")


def _format_summary_table(summary: dict[str, Any]) -> str:
    lines = [
        f"{'distro':<12} {'pg':<4} {'status':<10} reason",
        f"{'-' * 12} {'-' * 4} {'-' * 10} {'-' * 16}",
    ]
    for item in summary["results"]:
        reason = item.get("reason") or ""
        lines.append(f"{item['distro']:<12} {item['pg']:<4} {item['status']:<10} {reason}")
    lines.append(
        f"passed={summary['passed']}  failed={summary['failed']}  skipped={summary['skipped']}"
    )
    return "\n".join(lines)
