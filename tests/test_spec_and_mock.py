from pathlib import Path

from pgrx_builder.mock_ops import (
    RpmlintError,
    ensure_localrepo,
    filter_rpmlint_output,
    generate_chained_mock_cfg,
    run_rpmlint_filtered,
)
from pgrx_builder.pipeline import detect_license_files
from pgrx_builder.spec_gen import render_cargo_pgrx_spec, render_extension_spec

CONFIG = {
    "name": "postgresql_anonymizer",
    "version": "3.2.2",
    "source_url": (
        "https://gitlab.com/dalibo/postgresql_anonymizer/-/archive/"
        "3.2.2/postgresql_anonymizer-3.2.2.tar.gz"
    ),
    "vendor_base_url": "https://download.postgresql.org/pub/repos/yum/rust-sources",
    "upgrade_note": (
        "In-place upgrade from 1.x is not supported; the extension must be "
        "recreated in existing databases."
    ),
    "shared_preload_libraries": ["anon"],
    "summary": "Anonymization and data masking for PostgreSQL",
}

META = {
    "name": "postgresql_anonymizer",
    "version": "3.2.2",
    "pgrx_version": "0.19.1",
    "pgrx_series": "0.19",
    "cargo_pgrx_pkg": "cargo-pgrx019",
    "msrv": "1.85",
    "spdx_license": "(Apache-2.0 OR MIT) AND MIT AND PostgreSQL",
    "license_breakdown": {"(Apache-2.0 OR MIT)": 12, "MIT": 3, "PostgreSQL": 1},
    "license_files": ["LICENSE"],
    "spec_license_comment": (
        "# License audit from `cargo tree --offline --frozen` (normal+build, linux-gnu).\n"
        "# Unique SPDX expressions (count, expression):\n"
        "#   12  (Apache-2.0 OR MIT)\n"
        "#    3  MIT\n"
        "#    1  PostgreSQL\n"
        "# Combined License: (Apache-2.0 OR MIT) AND MIT AND PostgreSQL\n"
    ),
    "vendor_tarball": "postgresql_anonymizer-3.2.2-vendor.tar.xz",
}


def test_render_cargo_pgrx_spec(tmp_path: Path) -> None:
    spec = render_cargo_pgrx_spec(META, tmp_path / "cargo-pgrx019.spec", config=CONFIG)
    text = spec.read_text(encoding="utf-8")

    assert "Name:           cargo-pgrx019" in text
    assert "Release:        1PGDG%{?dist}" in text
    assert "Summary:        Cargo subcommand cargo-pgrx 0.19 for PostgreSQL extensions" in text
    assert "Süleyman Gülter <suleymangulter2@gmail.com> - 0.19.1-1PGDG" in text
    assert "pgrx-builder@localhost" not in text
    assert "/usr/bin/cargo-pgrx-{{ pgrx_series }}" not in text
    assert "%{_bindir}/cargo-pgrx-0.19" in text
    assert "%setup -q -n cargo-pgrx-0.19.1" in text
    assert "%setup -q -T -D -n cargo-pgrx-0.19.1 -a 1" in text
    assert 'replace-with = "vendored-sources"' in text
    assert 'directory = "vendor"' in text
    assert "%global debug_package %{nil}" not in text
    assert (
        "Source1:        https://download.postgresql.org/pub/repos/yum/"
        "rust-sources/cargo-pgrx/cargo-pgrx-0.19.1-vendor.tar.xz"
    ) in text
    assert (
        "Source2:        https://raw.githubusercontent.com/pgcentralfoundation/"
        "pgrx/v0.19.1/LICENSE#/cargo-pgrx-0.19.1-LICENSE"
    ) in text
    assert "BuildRequires:  make" in text
    assert "BuildRequires:  pkgconfig(openssl)" in text
    assert "cp -a %{SOURCE2} LICENSE" in text
    assert "%license LICENSE" in text
    assert "cargo build --offline --frozen --release" in text
    assert "CARGO_PROFILE_RELEASE_DEBUG=2" in text
    assert "CARGO_PROFILE_RELEASE_STRIP=none" in text


def test_render_extension_spec(tmp_path: Path) -> None:
    spec = render_extension_spec(CONFIG, META, 17, tmp_path / "postgresql_anonymizer_17.spec")
    text = spec.read_text(encoding="utf-8")

    assert "Name:           postgresql_anonymizer_%{pgmajorversion}" in text
    assert "Release:        1PGDG%{?dist}" in text
    assert "Süleyman Gülter <suleymangulter2@gmail.com> - 3.2.2-1PGDG" in text
    assert "pgrx-builder@localhost" not in text
    assert "Provides:" not in text
    assert "%global debug_package %{nil}" not in text
    assert (
        "Source0:        https://gitlab.com/dalibo/postgresql_anonymizer/-/archive/"
        "3.2.2/postgresql_anonymizer-3.2.2.tar.gz"
    ) in text
    assert (
        "Source1:        https://download.postgresql.org/pub/repos/yum/rust-sources/"
        "postgresql_anonymizer/postgresql_anonymizer-3.2.2-vendor.tar.xz"
    ) in text
    assert 'export CARGO_HOME="$PWD/.cargo-home"' in text
    assert 'export PGRX_HOME="$PWD/.pgrx-home"' in text
    assert "BuildRequires:  rust >= 1.85" in text
    assert "BuildRequires:  cargo >= 1.85" in text
    assert "BuildRequires:  cargo-pgrx019 = 0.19.1" in text
    assert "BuildRequires:  postgresql%{pgmajorversion}-devel" in text
    assert "server-devel" not in text
    assert "pg_server_config" not in text
    assert "PG_CONFIG=" not in text
    assert "BuildRequires:  gcc" in text
    assert "%if 0%{?suse_version}" in text
    assert "BuildRequires:  clang19" in text
    assert "BuildRequires:  clang19-devel" in text
    assert "BuildRequires:  clang" in text
    assert "BuildRequires:  clang-devel" in text
    assert "BuildRequires:  rustfmt" in text
    assert "#    1  PostgreSQL" in text
    assert "License:        (Apache-2.0 OR MIT) AND MIT AND PostgreSQL" in text
    assert "URL:            https://gitlab.com/dalibo/postgresql_anonymizer\n" in text
    assert "In-place upgrade from 1.x is not supported" in text
    assert text.index("#   12  (Apache-2.0 OR MIT)") < text.index("License:")
    assert "CARGO_PROFILE_RELEASE_DEBUG=2" in text
    assert "CARGO_PROFILE_RELEASE_STRIP=none" in text
    assert '%{?build_rustflags:export RUSTFLAGS="%{build_rustflags}"}' in text
    assert "export PATH=%{pginstdir}/bin:$PATH" in text
    assert "cargo-pgrx-0.19 pgrx init --no-run --pg%{pgmajorversion}=%{pginstdir}/bin/pg_config" in text
    assert "cargo-pgrx-0.19 pgrx package --pg-config %{pginstdir}/bin/pg_config" in text
    assert "target/release/*-pg%{pgmajorversion}/" in text
    assert "%files -f pgrx-installed.files" in text
    assert "%license LICENSE" in text
    assert "%setup -q -n %{srcname}-%{version}" in text
    assert "%setup -q -T -D -n %{srcname}-%{version} -a 1" in text
    assert 'replace-with = "vendored-sources"' in text


def test_detect_license_files(tmp_path: Path) -> None:
    (tmp_path / "LICENSE.md").write_text("license", encoding="utf-8")
    (tmp_path / "copying.txt").write_text("copying", encoding="utf-8")
    (tmp_path / "README.md").write_text("readme", encoding="utf-8")
    sub = tmp_path / "docs"
    sub.mkdir()
    (sub / "LICENSE").write_text("nested", encoding="utf-8")
    (tmp_path / "license_dir").mkdir()

    assert detect_license_files(tmp_path) == ["LICENSE.md", "copying.txt"]
    assert detect_license_files(sub / "empty") == []
    empty_dir = tmp_path / "empty_dir"
    empty_dir.mkdir()
    assert detect_license_files(empty_dir) == []


def test_render_extension_spec_license_files_variants(tmp_path: Path) -> None:
    multi_meta = {**META, "license_files": ["LICENSE.md", "COPYING"]}
    multi_spec = render_extension_spec(CONFIG, multi_meta, 17, tmp_path / "multi.spec")
    multi_text = multi_spec.read_text(encoding="utf-8")
    assert "%license LICENSE.md COPYING\n" in multi_text

    empty_meta = {**META, "license_files": []}
    empty_spec = render_extension_spec(CONFIG, empty_meta, 17, tmp_path / "empty.spec")
    empty_text = empty_spec.read_text(encoding="utf-8")
    assert "%license" not in empty_text
    assert "%files -f pgrx-installed.files\n\n%changelog" in empty_text


def test_render_extension_spec_lockfile_patch_extra_data_and_default_msrv(tmp_path: Path) -> None:
    cfg = {
        **CONFIG,
        "extra_data_files": [
            {
                "dest": "extension/anon",
                "sources": ["data/*.csv", "data/en_US/fake/*.csv"],
            }
        ],
    }
    meta = {
        **META,
        "crate_name": "anon",
        "msrv": None,
        "lockfile_patched": True,
    }
    spec = render_extension_spec(cfg, meta, 18, tmp_path / "postgresql_anonymizer_18.spec")
    text = spec.read_text(encoding="utf-8")

    assert "BuildRequires:  rust >= 1.96" in text
    assert "BuildRequires:  cargo >= 1.96" in text
    assert 'sed -i \'/^name = "anon"$/{n;s/^version = ".*"/version = "%{version}"/;}\' Cargo.lock' in text
    assert 'install -d -m 0755 "%{buildroot}%{pginstdir}/share/extension/anon"' in text
    assert (
        'install -p -m 0644 data/*.csv data/en_US/fake/*.csv '
        '"%{buildroot}%{pginstdir}/share/extension/anon/"'
    ) in text
    assert 'echo "%dir %{pginstdir}/share/extension/anon" >> pgrx-installed.files' in text


def test_ensure_localrepo_skips_copy_when_source_is_already_in_repo(
    tmp_path: Path, monkeypatch
) -> None:
    repo = tmp_path / "localrepo"
    repo.mkdir()
    rpm = repo / "cargo-pgrx019-0.19.1-1.fc45.x86_64.rpm"
    rpm.write_bytes(b"rpm")
    recorded: list[list[str]] = []

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, check=False, capture_output=True, text=True):
        recorded.append(list(cmd))
        return Result()

    monkeypatch.setattr("pgrx_builder.mock_ops.subprocess.run", fake_run)
    ensure_localrepo([rpm], repo)
    assert rpm.read_bytes() == b"rpm"
    assert recorded and recorded[0][0] == "createrepo_c"


def test_generate_chained_mock_cfg_format(tmp_path: Path) -> None:
    base = tmp_path / "fedora-45.cfg"
    base.write_text("config_opts['root'] = 'fedora-45-x86_64'\n", encoding="utf-8")
    repo = tmp_path / "localrepo"
    repo.mkdir()
    out = tmp_path / "chained.cfg"

    generate_chained_mock_cfg(base, repo, "pgdg-fedora-45-pg17-x86_64", out)
    text = out.read_text(encoding="utf-8")

    assert f"include('{base.resolve().as_posix()}')" in text
    assert "config_opts['root'] = 'pgdg-fedora-45-pg17-x86_64'" in text
    assert "config_opts['dnf.conf'] += " in text
    assert "[localpgrx]" in text
    assert f"baseurl=file://{repo.resolve().as_posix()}" in text
    assert "gpgcheck=0" in text
    assert "enabled=1" in text
    assert "config_opts['isolation'] = 'simple'" in text


def test_rpmlint_allowlist_keeps_wiki_items_and_debugsource_dups_only() -> None:
    output = """
postgresql_anonymizer_17.x86_64: W: no-soname /usr/pgsql-17/lib/anon.so
postgresql_anonymizer_17.x86_64: W: spelling-error Summary(en-US) subcommand
postgresql_anonymizer_17.x86_64: E: spelling-error %description - pgrx
postgresql_anonymizer_17.x86_64: E: spelling-error %description - preload
postgresql_anonymizer_17.x86_64: E: crypto-policy-non-compliance-openssl /usr/pgsql-17/lib/anon.so
cargo-pgrx019-debugsource.x86_64: E: files-duplicated-waste 106240
======== 2 packages and 1 specfiles checked; 3 errors, 2 warnings
"""
    assert filter_rpmlint_output(output) == []

    non_debugsource_dup = "cargo-pgrx019.x86_64: E: files-duplicated-waste 106240\n"
    leftover = filter_rpmlint_output(non_debugsource_dup)
    assert len(leftover) == 1
    assert "files-duplicated-waste" in leftover[0]


def test_rpmlint_allowlist_reports_real_errors() -> None:
    output = """
postgresql_anonymizer_17.x86_64: W: no-soname /usr/pgsql-17/lib/anon.so
postgresql_anonymizer_17.x86_64: E: unpackaged-files
postgresql_anonymizer_17.x86_64: E: missing-call-to-setgroups
"""
    leftover = filter_rpmlint_output(output)
    assert "unpackaged-files" in leftover[0]
    assert any("missing-call-to-setgroups" in line for line in leftover)


def test_run_rpmlint_filtered_writes_raw_log_and_raises_on_real_errors(
    tmp_path: Path, monkeypatch
) -> None:
    raw_log = tmp_path / "rpmlint-raw.log"

    class Result:
        stdout = (
            "pkg.spec: W: spelling-error %description pgrx\n"
            "pkg.x86_64: E: unpackaged-files\n"
        )
        stderr = ""
        returncode = 1

    monkeypatch.setattr("pgrx_builder.mock_ops.subprocess.run", lambda *args, **kwargs: Result())
    try:
        run_rpmlint_filtered(["/tmp/pkg.spec", "/tmp/pkg.src.rpm", "/tmp/pkg.rpm"], raw_log_path=raw_log)
        raise AssertionError("expected RpmlintError")
    except RpmlintError as exc:
        assert "unpackaged-files" in str(exc)
    assert raw_log.is_file()
    assert "pkg.spec: W: spelling-error" in raw_log.read_text(encoding="utf-8")
    assert "pkg.x86_64: E: unpackaged-files" in raw_log.read_text(encoding="utf-8")


def test_run_mock_rebuild_removes_stale_rpms(tmp_path: Path, monkeypatch) -> None:
    from pgrx_builder.mock_ops import run_mock_rebuild

    result_dir = tmp_path / "results"
    result_dir.mkdir()
    stale = result_dir / "postgresql17-anonymizer-3.2.2-1.fc45.x86_64.rpm"
    stale.write_bytes(b"stale")
    fresh = result_dir / "postgresql_anonymizer_17-3.2.2-1.fc45.x86_64.rpm"
    cfg = tmp_path / "chained.cfg"
    cfg.write_text("", encoding="utf-8")
    srpm = tmp_path / "pkg.src.rpm"
    srpm.write_bytes(b"")

    class Result:
        returncode = 0
        stdout = ""
        stderr = ""

    def fake_run(cmd, check=False, capture_output=True, text=True):
        assert not stale.exists()
        fresh.write_bytes(b"fresh")
        return Result()

    monkeypatch.setattr("pgrx_builder.mock_ops.subprocess.run", fake_run)
    rpms = run_mock_rebuild(cfg, srpm, result_dir)
    assert rpms == [fresh]


def test_render_extension_spec_archive_dir_release_tag_and_extra_flags(tmp_path: Path) -> None:
    cfg = {
        "name": "pg_deltax",
        "version": "0.2.1",
        "release_tag": "0.1.20260813git33151a6",
        "cargo_pgrx_release_tag": "0.1",
        "source_url": "https://github.com/xataio/deltax/archive/33151a6/deltax-33151a6.tar.gz",
        "archive_dir": "deltax-33151a6",
        "build_requires": ["pkgconfig(libzstd)"],
        "extra_rustflags": "-C link-args=-Wl,--unresolved-symbols=ignore-in-object-files",
        "shared_preload_libraries": ["pg_deltax"],
    }
    meta = {
        **META,
        "name": "pg_deltax",
        "crate_name": "pg_deltax",
        "version": "0.2.1",
        "pgrx_version": "0.17.0",
        "pgrx_series": "0.17",
        "cargo_pgrx_pkg": "cargo-pgrx017",
        "vendor_tarball": "pg_deltax-0.2.1-vendor.tar.xz",
    }
    cargo_spec = render_cargo_pgrx_spec(meta, tmp_path / "cargo-pgrx017.spec", config=cfg)
    cargo_text = cargo_spec.read_text(encoding="utf-8")
    assert "Release:        0.1%{?dist}" in cargo_text
    assert "Süleyman Gülter <suleymangulter2@gmail.com> - 0.17.0-0.1" in cargo_text
    assert "PGDG" not in cargo_text.split("Release:")[1].splitlines()[0]

    spec = render_extension_spec(cfg, meta, 18, tmp_path / "pg_deltax_18.spec")
    text = spec.read_text(encoding="utf-8")

    assert "Name:           pg_deltax_%{pgmajorversion}" in text
    assert "Release:        0.1.20260813git33151a6%{?dist}" in text
    assert "Süleyman Gülter <suleymangulter2@gmail.com> - 0.2.1-0.1.20260813git33151a6" in text
    assert "%setup -q -n deltax-33151a6" in text
    assert "%setup -q -T -D -n deltax-33151a6 -a 1" in text
    assert "BuildRequires:  pkgconfig(libzstd)" in text
    assert (
        'export RUSTFLAGS="${RUSTFLAGS:+$RUSTFLAGS }-C link-args=-Wl,--unresolved-symbols=ignore-in-object-files"'
        in text
    )
    assert "cat >> .cargo/config.toml << 'EOF'" in text

