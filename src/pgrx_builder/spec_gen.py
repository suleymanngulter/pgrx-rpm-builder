"""Render PGDG-style RPM spec files from Jinja2 templates."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from jinja2 import Environment, FileSystemLoader, StrictUndefined

from pgrx_builder.cargo_ops import (
    _spec_license_comment as format_spec_license_comment,
    combine_spdx_licenses,
)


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


def render_cargo_pgrx_spec(meta: dict[str, Any], output_path: str | Path) -> Path:
    """Write the cargo-pgrxNNN spec for the pgrx series in ``meta``."""
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    license_comment = str(meta.get("cargo_pgrx_spec_license_comment") or "").rstrip()
    if license_comment:
        license_comment += "\n"
    rendered = _env().get_template("cargo-pgrx.spec.j2").render(
        cargo_pgrx_pkg=meta["cargo_pgrx_pkg"],
        pgrx_version=meta["pgrx_version"],
        pgrx_series=meta["pgrx_series"],
        msrv=meta.get("msrv") or _default_msrv(meta),
        spdx_license=meta.get("cargo_pgrx_spdx_license") or "Apache-2.0 OR MIT",
        spec_license_comment=license_comment,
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
    source1 = str(config.get("vendor_url") or meta["vendor_tarball"]).strip()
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

    rendered = _env().get_template("extension.spec.j2").render(
        srcname=name,
        crate_name=str(meta.get("crate_name") or name),
        short_name=_short_name(name),
        name=name,
        version=version,
        pg_version=int(pg_version),
        summary=config.get("summary") or f"{name} PostgreSQL extension",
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
        shared_preload_libraries=list(config.get("shared_preload_libraries") or []),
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


def _short_name(crate_name: str) -> str:
    name = crate_name
    if name.startswith("postgresql_"):
        name = name[len("postgresql_") :]
    return name.replace("_", "-")
