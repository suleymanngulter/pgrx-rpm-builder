"""Render PGDG-style RPM spec files from Jinja2 templates."""

from __future__ import annotations

import re
import textwrap
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from pgrx_builder.cargo_ops import (
    _spec_license_comment as format_spec_license_comment,
    combine_spdx_licenses,
)

DEFAULT_VENDOR_BASE_URL = "https://download.postgresql.org/pub/repos/yum/rust-sources"
DEFAULT_PACKAGER = "Süleyman Gülter <suleymangulter2@gmail.com>"
DEFAULT_CHANGELOG_DATE = "Fri Nov 27 2026"


def templates_dir() -> Path:
    for candidate in (
        Path(__file__).parent / "templates",
        Path(__file__).resolve().parents[2] / "templates",
        Path.cwd() / "templates",
    ):
        if candidate.is_dir() and (candidate / "extension.spec.j2").is_file():
            return candidate
    raise FileNotFoundError("Could not locate templates/ with extension.spec.j2")


def _env() -> Environment:
    return Environment(
        loader=FileSystemLoader(str(templates_dir())),
        undefined=StrictUndefined,
        autoescape=False,
        keep_trailing_newline=True,
    )


def _default_msrv(meta: dict[str, Any]) -> str:
    series = str(meta.get("pgrx_series") or "")
    parts = [int(p) for p in re.findall(r"\d+", series)]
    if len(parts) >= 2 and (parts[0], parts[1]) >= (0, 19):
        return "1.96"
    return "1.85"


def render_cargo_pgrx_spec(
    meta: dict[str, Any],
    output_path: str | Path,
    config: dict[str, Any] | None = None,
) -> Path:
    """Write the cargo-pgrxNNN spec for the pgrx series in ``meta``."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    cfg = config or {}
    pgrx_version = str(meta["pgrx_version"])
    vendor_base = str(
        cfg.get("vendor_base_url")
        or meta.get("vendor_base_url")
        or DEFAULT_VENDOR_BASE_URL
    ).rstrip("/")
    vendor_url = str(
        cfg.get("cargo_pgrx_vendor_url")
        or meta.get("cargo_pgrx_vendor_url")
        or f"{vendor_base}/cargo-pgrx/cargo-pgrx-{pgrx_version}-vendor.tar.xz"
    ).strip()
    license_url = str(
        cfg.get("cargo_pgrx_license_url")
        or meta.get("cargo_pgrx_license_url")
        or (
            "https://raw.githubusercontent.com/pgcentralfoundation/pgrx/"
            f"v{pgrx_version}/LICENSE#/cargo-pgrx-{pgrx_version}-LICENSE"
        )
    ).strip()

    license_comment = str(meta.get("cargo_pgrx_spec_license_comment") or "").rstrip()
    if license_comment:
        license_comment += "\n"
    cargo_release_tag = str(
        cfg.get("cargo_pgrx_release_tag")
        or meta.get("cargo_pgrx_release_tag")
        or "1PGDG"
    ).strip()
    rendered = _env().get_template("cargo-pgrx.spec.j2").render(
        cargo_pgrx_pkg=meta["cargo_pgrx_pkg"],
        pgrx_version=pgrx_version,
        release_tag=cargo_release_tag,
        pgrx_series=meta["pgrx_series"],
        msrv=meta.get("msrv") or _default_msrv(meta),
        spdx_license=meta.get("cargo_pgrx_spdx_license") or "Apache-2.0 OR MIT",
        spec_license_comment=license_comment,
        vendor_url=vendor_url,
        license_url=license_url,
        packager=str(cfg.get("packager") or meta.get("packager") or DEFAULT_PACKAGER).strip(),
        changelog_date=str(
            cfg.get("changelog_date") or meta.get("changelog_date") or DEFAULT_CHANGELOG_DATE
        ).strip(),
    )
    output_path.write_text(rendered, encoding="utf-8")
    return output_path


def render_extension_spec(
    config: dict[str, Any],
    meta: dict[str, Any],
    pg_version: int | str,
    output_path: str | Path,
) -> Path:
    """Write the PGDG pgrx extension spec for one PostgreSQL major version."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    name = str(config["name"])
    version = str(config.get("version") or meta.get("version"))
    source_url = str(config.get("source_url") or "").strip()
    source0 = source_url if source_url else f"{name}-{version}.tar.gz"
    vendor_filename = str(meta["vendor_tarball"]).strip()
    if config.get("vendor_url"):
        source1 = str(config["vendor_url"]).strip()
    elif config.get("vendor_base_url") or meta.get("vendor_base_url"):
        vendor_base = str(config.get("vendor_base_url") or meta.get("vendor_base_url")).rstrip("/")
        source1 = f"{vendor_base}/{name}/{vendor_filename}"
    else:
        source1 = f"{DEFAULT_VENDOR_BASE_URL}/{name}/{vendor_filename}"

    raw_spdx = str(meta.get("spdx_license") or "NOASSERTION")
    spdx_license = raw_spdx if raw_spdx == "NOASSERTION" else combine_spdx_licenses([raw_spdx])
    license_comment = str(meta.get("spec_license_comment") or "").rstrip() + "\n"
    if license_comment.strip() in ("", "#"):
        breakdown = meta.get("license_breakdown") or {}
        license_comment = format_spec_license_comment(
            breakdown,
            spdx_license,
        )

    raw_extra = config.get("extra_data_files") or []
    extra_data_files = [
        {
            "dest": str(entry["dest"]).strip("/"),
            "sources": [str(s) for s in (entry.get("sources") or []) if str(s).strip()],
        }
        for entry in raw_extra
        if isinstance(entry, dict) and entry.get("dest") and entry.get("sources")
    ]

    raw_summary = str(config.get("summary") or f"PostgreSQL extension {name}").strip().rstrip(".")
    if raw_summary:
        raw_summary = raw_summary[0].upper() + raw_summary[1:]

    raw_upgrade_note = str(config.get("upgrade_note") or "").strip()
    wrapped_upgrade_note = (
        textwrap.fill(re.sub(r"\s+", " ", raw_upgrade_note), width=72)
        if raw_upgrade_note
        else ""
    )

    raw_archive_dir = str(config.get("archive_dir") or meta.get("archive_dir") or "").strip()
    setup_dir = (
        raw_archive_dir
        if raw_archive_dir and raw_archive_dir != f"{name}-{version}"
        else "%{srcname}-%{version}"
    )
    release_tag = str(config.get("release_tag") or meta.get("release_tag") or "1PGDG").strip()
    build_requires = [
        str(req).strip()
        for req in (config.get("build_requires") or [])
        if str(req).strip()
    ]
    extra_rustflags = str(config.get("extra_rustflags") or "").strip()

    rendered = _env().get_template("extension.spec.j2").render(
        srcname=name,
        crate_name=str(meta.get("crate_name") or name),
        name=name,
        version=version,
        release_tag=release_tag,
        setup_dir=setup_dir,
        pg_version=int(pg_version),
        summary=raw_summary,
        url=_project_url(config),
        source0=source0,
        vendor_tarball=source1,
        msrv=meta.get("msrv") or _default_msrv(meta),
        cargo_pgrx_pkg=meta["cargo_pgrx_pkg"],
        pgrx_version=meta["pgrx_version"],
        pgrx_series=meta["pgrx_series"],
        spdx_license=spdx_license,
        spec_license_comment=license_comment,
        lockfile_patched=bool(meta.get("lockfile_patched")),
        license_files=[str(item) for item in (meta.get("license_files") or [])],
        extra_data_files=extra_data_files,
        build_requires=build_requires,
        extra_rustflags=extra_rustflags,
        upgrade_note=wrapped_upgrade_note,
        shared_preload_libraries=list(config.get("shared_preload_libraries") or []),
        packager=str(config.get("packager") or meta.get("packager") or DEFAULT_PACKAGER).strip(),
        changelog_date=str(
            config.get("changelog_date") or meta.get("changelog_date") or DEFAULT_CHANGELOG_DATE
        ).strip(),
    )
    output_path.write_text(rendered, encoding="utf-8")
    return output_path


def _project_url(config: dict[str, Any]) -> str:
    explicit = str(config.get("homepage") or config.get("url") or "").strip()
    if explicit:
        return explicit
    source_url = str(config.get("source_url") or "").strip()
    if not source_url:
        return "https://www.postgresql.org/"
    trimmed = re.sub(r"/(?:-/archive|archive|releases/download)/.*$", "", source_url)
    if trimmed != source_url:
        return trimmed
    return source_url
