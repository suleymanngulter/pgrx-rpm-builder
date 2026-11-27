"""Cargo metadata, lockfile repair, vendoring, and SPDX license audit."""

from __future__ import annotations

import os
import re
import subprocess
import tomllib
from collections import Counter
from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterator

VENDORED_SOURCES_CONFIG = """\
[source.crates-io]
replace-with = "vendored-sources"

[source.vendored-sources]
directory = "vendor"
"""


@dataclass
class CrateAnalysis:
    name: str
    version: str
    pgrx_version: str
    pgrx_series: str
    cargo_pgrx_pkg: str
    msrv: str | None
    lockfile_patched: bool


@dataclass
class LicenseAudit:
    spdx_license: str
    license_breakdown: dict[str, int]
    spec_comment: str


def pgrx_series(pgrx_version: str) -> str:
    """Return the pgrx series name, e.g. ``0.19.1`` -> ``0.19``."""
    major, minor, *_rest = _version_parts(pgrx_version)
    return f"{major}.{minor}"


def cargo_pgrx_pkg(pgrx_version: str) -> str:
    """Return the PGDG cargo-pgrx package name, e.g. ``0.19.1`` -> ``cargo-pgrx019``."""
    major, minor, *_rest = _version_parts(pgrx_version)
    return f"cargo-pgrx{major}{minor:02d}"


def analyze_crate(source_dir: str | Path) -> CrateAnalysis:
    """Parse Cargo.toml / Cargo.lock and repair a mismatched package version."""
    source_dir = Path(source_dir)
    cargo_toml_path = source_dir / "Cargo.toml"
    cargo_lock_path = source_dir / "Cargo.lock"
    if not cargo_toml_path.is_file():
        raise FileNotFoundError(f"Cargo.toml not found in {source_dir}")
    if not cargo_lock_path.is_file():
        raise FileNotFoundError(f"Cargo.lock not found in {source_dir}")

    cargo_toml = _load_toml(cargo_toml_path)
    cargo_lock = _load_toml(cargo_lock_path)

    name, version = _package_identity(cargo_toml)
    msrv = _msrv(cargo_toml)
    pgrx_version = _pgrx_version(cargo_toml, cargo_lock)
    lockfile_patched = fix_cargo_lock(cargo_lock_path, name, version)

    return CrateAnalysis(
        name=name,
        version=version,
        pgrx_version=pgrx_version,
        pgrx_series=pgrx_series(pgrx_version),
        cargo_pgrx_pkg=cargo_pgrx_pkg(pgrx_version),
        msrv=msrv,
        lockfile_patched=lockfile_patched,
    )


def fix_cargo_lock(lock_path: str | Path, package_name: str, version: str) -> bool:
    """Patch ``package_name`` in Cargo.lock when its version does not match ``version``."""
    lock_path = Path(lock_path)
    original = lock_path.read_text(encoding="utf-8")
    lock_data = tomllib.loads(original)

    mismatched = False
    for package in lock_data.get("package") or []:
        if package.get("name") == package_name and str(package.get("version")) != version:
            mismatched = True
            break

    if not mismatched:
        return False

    pattern = re.compile(
        rf'(^\[\[package\]\]\nname = "{re.escape(package_name)}"\nversion = ")[^"]+(")',
        re.MULTILINE,
    )
    patched, count = pattern.subn(rf"\g<1>{version}\g<2>", original, count=1)
    if count != 1:
        raise ValueError(
            f"Could not patch Cargo.lock version for {package_name} -> {version}"
        )

    lock_path.write_text(patched, encoding="utf-8")
    return True


def create_vendor_tarball(
    source_dir: str | Path,
    output_path: str | Path,
    locked: bool = True,
) -> Path:
    """Vendor crates and write a deterministic ``vendor/`` tarball."""
    source_dir = Path(source_dir)
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)

    vendor_cmd = ["cargo", "vendor"]
    if locked:
        vendor_cmd.append("--locked")
    vendor_cmd.append("vendor")
    _run(vendor_cmd, cwd=source_dir)

    vendor_dir = source_dir / "vendor"
    if not vendor_dir.is_dir():
        raise FileNotFoundError(f"cargo vendor did not create {vendor_dir}")

    tar = subprocess.Popen(
        [
            "tar",
            "--sort=name",
            "--mtime=@0",
            "--owner=0",
            "--group=0",
            "--numeric-owner",
            "-cf",
            "-",
            "vendor",
        ],
        cwd=source_dir,
        stdout=subprocess.PIPE,
    )
    assert tar.stdout is not None
    try:
        with output_path.open("wb") as archive:
            xz = subprocess.run(
                ["xz", "-T0", "-6"],
                stdin=tar.stdout,
                stdout=archive,
                check=False,
            )
    finally:
        tar.stdout.close()
        tar.wait()

    if tar.returncode:
        raise subprocess.CalledProcessError(tar.returncode, tar.args)
    if xz.returncode:
        raise subprocess.CalledProcessError(xz.returncode, xz.args)

    return output_path


def detect_license_spdx_from_files(source_dir: str | Path) -> str | None:
    """Infer an SPDX identifier from root LICENSE*/COPYING* files when Cargo.toml omits license."""
    root = Path(source_dir)
    if not root.is_dir():
        return None

    candidates = sorted(
        entry
        for entry in root.iterdir()
        if entry.is_file() and entry.name.lower().startswith(("license", "copying"))
    )
    found: list[str] = []
    for path in candidates:
        try:
            raw = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        lowered = re.sub(r"\s+", " ", raw.lower())
        if (
            "the postgresql license" in lowered
            or (
                "permission to use, copy, modify, and distribute this software and its documentation"
                in lowered
                and "without a written agreement" in lowered
            )
        ):
            found.append("PostgreSQL")
        elif "apache license" in lowered and "version 2.0" in lowered:
            found.append("Apache-2.0")
        elif "permission is hereby granted, free of charge, to any person obtaining a copy" in lowered:
            found.append("MIT")
        elif "mozilla public license version 2.0" in lowered:
            found.append("MPL-2.0")
        elif "redistribution and use in source and binary forms" in lowered:
            if "neither the name of" in lowered:
                found.append("BSD-3-Clause")
            else:
                found.append("BSD-2-Clause")
        elif "permission to use, copy, modify, and/or distribute this software for any purpose" in lowered:
            found.append("ISC")

    if not found:
        return None
    return combine_spdx_licenses(found)


def _manifest_license(source_dir: Path) -> str | None:
    cargo_toml_path = source_dir / "Cargo.toml"
    if not cargo_toml_path.is_file():
        return None
    try:
        cargo_toml = _load_toml(cargo_toml_path)
    except (OSError, tomllib.TOMLDecodeError):
        return None
    pkg = cargo_toml.get("package")
    if isinstance(pkg, Mapping):
        lic = pkg.get("license")
        if isinstance(lic, str) and lic.strip():
            return lic.strip()
        if isinstance(lic, Mapping) and lic.get("workspace"):
            ws = cargo_toml.get("workspace")
            if isinstance(ws, Mapping) and isinstance(ws.get("package"), Mapping):
                ws_lic = ws["package"].get("license")
                if isinstance(ws_lic, str) and ws_lic.strip():
                    return ws_lic.strip()
    return None


def audit_licenses(
    source_dir: str | Path,
    root_license: str | None = None,
) -> LicenseAudit:
    """Collect unique SPDX licenses from an offline ``cargo tree`` of vendored sources."""
    source_dir = Path(source_dir)
    with _vendored_cargo_config(source_dir):
        result = _run(
            [
                "cargo",
                "tree",
                "--offline",
                "--frozen",
                "-e",
                "normal,build",
                "--target",
                "x86_64-unknown-linux-gnu",
                "--prefix",
                "none",
                "--format",
                "{l}",
            ],
            cwd=source_dir,
        )

    counts: Counter[str] = Counter()
    for raw_line in result.stdout.splitlines():
        license_expr = raw_line.replace(" (*)", "").strip()
        if license_expr:
            counts[normalize_spdx_expression(license_expr)] += 1

    if _manifest_license(source_dir) is None:
        fallback = (root_license or "").strip() or detect_license_spdx_from_files(source_dir)
        if fallback:
            counts[normalize_spdx_expression(fallback)] += 1

    breakdown = dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))
    spdx_license = combine_spdx_licenses(counts)
    spec_comment = _spec_license_comment(breakdown, spdx_license)
    return LicenseAudit(
        spdx_license=spdx_license,
        license_breakdown=breakdown,
        spec_comment=spec_comment,
    )


def _version_parts(version: str) -> tuple[int, int, str]:
    match = re.match(r"^(\d+)\.(\d+)", version)
    if not match:
        raise ValueError(f"Cannot parse pgrx version: {version!r}")
    return int(match.group(1)), int(match.group(2)), version


def _load_toml(path: Path) -> dict[str, Any]:
    with path.open("rb") as fh:
        return tomllib.load(fh)


def _package_identity(cargo_toml: Mapping[str, Any]) -> tuple[str, str]:
    package = cargo_toml.get("package")
    if not isinstance(package, Mapping):
        raise ValueError("Cargo.toml is missing a [package] table")
    name = package.get("name")
    version = package.get("version")
    if not name or not version:
        raise ValueError("Cargo.toml [package] must define name and version")
    return str(name), str(version)


def resolve_effective_msrv(
    source_dir: str | Path,
    crate_msrv: str | None = None,
    pgrx_version: str | None = None,
) -> str:
    """Compute the highest MSRV across the crate, vendored dependencies, and pgrx series floor."""
    candidates: list[str] = []
    if crate_msrv:
        candidates.append(str(crate_msrv))

    root = Path(source_dir)
    cargo_toml_path = root / "Cargo.toml"
    if cargo_toml_path.is_file():
        cargo_toml = _load_toml(cargo_toml_path)
        pkg = cargo_toml.get("package")
        if isinstance(pkg, Mapping) and str(pkg.get("edition")) == "2024":
            candidates.append("1.85")

    vendor_dir = root / "vendor"
    if vendor_dir.is_dir():
        for child_toml in vendor_dir.glob("*/Cargo.toml"):
            try:
                data = _load_toml(child_toml)
            except (OSError, tomllib.TOMLDecodeError):
                continue
            dep_msrv = _msrv(data)
            if dep_msrv:
                candidates.append(dep_msrv)

    if pgrx_version:
        major, minor, *_ = _version_parts(pgrx_version)
        if (major, minor) >= (0, 19):
            candidates.append("1.96")

    if not candidates:
        return "1.96"

    best = max(candidates, key=_rust_version_tuple)
    parts = _rust_version_tuple(best)
    return f"{parts[0]}.{parts[1]}" if len(parts) >= 2 else best


def _rust_version_tuple(version: str) -> tuple[int, ...]:
    nums = [int(x) for x in re.findall(r"\d+", version)]
    return tuple(nums[:2]) if len(nums) >= 2 else tuple(nums)


def _msrv(cargo_toml: Mapping[str, Any]) -> str | None:
    package = cargo_toml.get("package")
    if isinstance(package, Mapping) and package.get("rust-version"):
        return str(package["rust-version"])
    workspace = cargo_toml.get("workspace")
    if isinstance(workspace, Mapping):
        workspace_package = workspace.get("package")
        if isinstance(workspace_package, Mapping) and workspace_package.get("rust-version"):
            return str(workspace_package["rust-version"])
    return None


def _pgrx_version(cargo_toml: Mapping[str, Any], cargo_lock: Mapping[str, Any]) -> str:
    for package in cargo_lock.get("package") or []:
        if package.get("name") == "pgrx" and package.get("version"):
            return str(package["version"])

    for table in (
        cargo_toml.get("dependencies"),
        cargo_toml.get("workspace", {}).get("dependencies")
        if isinstance(cargo_toml.get("workspace"), Mapping)
        else None,
    ):
        if isinstance(table, Mapping) and "pgrx" in table:
            parsed = _dependency_version(table["pgrx"])
            if parsed:
                return parsed

    raise ValueError("pgrx version not found in Cargo.lock or Cargo.toml")


def _dependency_version(dep: Any) -> str | None:
    if isinstance(dep, str):
        return dep.lstrip("=<>~^ ")
    if isinstance(dep, Mapping) and dep.get("version"):
        return str(dep["version"]).lstrip("=<>~^ ")
    return None


def _strip_outer_parens(expr: str) -> str:
    expr = expr.strip()
    while expr.startswith("(") and expr.endswith(")"):
        depth = 0
        balanced = True
        for idx, ch in enumerate(expr):
            if ch == "(":
                depth += 1
            elif ch == ")":
                depth -= 1
                if depth == 0 and idx < len(expr) - 1:
                    balanced = False
                    break
        if balanced and depth == 0:
            expr = expr[1:-1].strip()
        else:
            break
    return expr


def _split_top_level(expr: str, operator: str) -> list[str]:
    parts: list[str] = []
    depth = 0
    start = 0
    i = 0
    token = f" {operator} "
    upper = expr.upper()
    while i < len(expr):
        ch = expr[i]
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0 and upper.startswith(token, i):
            parts.append(expr[start:i].strip())
            i += len(token)
            start = i
            continue
        i += 1
    parts.append(expr[start:].strip())
    return [part for part in parts if part]


def normalize_spdx_expression(expr: str) -> str:
    """Convert legacy Cargo ``/`` syntax to SPDX ``OR`` and canonicalize ordering."""
    cleaned = _strip_outer_parens(re.sub(r"\s*/\s*", " OR ", expr.strip()))
    if not cleaned:
        return "NOASSERTION"

    and_parts = _split_top_level(cleaned, "AND")
    if len(and_parts) > 1:
        normalized = sorted({normalize_spdx_expression(part) for part in and_parts})
        return " AND ".join(normalized)

    or_parts = _split_top_level(cleaned, "OR")
    if len(or_parts) > 1:
        normalized = sorted({normalize_spdx_expression(part) for part in or_parts})
        return "(" + " OR ".join(normalized) + ")"

    return cleaned


def combine_spdx_licenses(expressions: list[str] | set[str] | Counter[str]) -> str:
    """Merge normalized SPDX expressions into a deduplicated ``AND`` expression."""
    conjuncts: set[str] = set()
    for expr in expressions:
        normalized = normalize_spdx_expression(expr)
        for part in _split_top_level(normalized, "AND"):
            conjuncts.add(part)
    if not conjuncts:
        return "NOASSERTION"
    return " AND ".join(sorted(conjuncts))


def _spec_license_comment(breakdown: Mapping[str, int], spdx_license: str) -> str:
    lines = [
        "# License audit from `cargo tree --offline --frozen` (normal+build, linux-gnu).",
        "# Unique SPDX expressions (count, expression):",
    ]
    width = max((len(str(count)) for count in breakdown.values()), default=1)
    for expr, count in breakdown.items():
        lines.append(f"#   {count:>{width}}  {expr}")
    lines.append(f"# Combined License: {spdx_license}")
    return "\n".join(lines) + "\n"


@contextmanager
def _vendored_cargo_config(source_dir: Path) -> Iterator[None]:
    cargo_dir = source_dir / ".cargo"
    config_path = cargo_dir / "config.toml"
    cargo_dir.mkdir(parents=True, exist_ok=True)
    previous = config_path.read_text(encoding="utf-8") if config_path.exists() else None
    merged = (
        previous.rstrip() + "\n\n" + VENDORED_SOURCES_CONFIG
        if previous and previous.strip()
        else VENDORED_SOURCES_CONFIG
    )
    config_path.write_text(merged, encoding="utf-8")
    try:
        yield
    finally:
        if previous is None:
            config_path.unlink(missing_ok=True)
            if not any(cargo_dir.iterdir()):
                cargo_dir.rmdir()
        else:
            config_path.write_text(previous, encoding="utf-8")


def _run(cmd: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env.setdefault("CARGO_TERM_COLOR", "never")
    env.setdefault("CARGO_NET_RETRY", "5")
    result = subprocess.run(
        cmd,
        cwd=cwd,
        env=env,
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise subprocess.CalledProcessError(
            result.returncode,
            cmd,
            output=result.stdout,
            stderr=detail,
        )
    return result
