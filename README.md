# pgrx-rpm-builder

Offline `mock`-based RPM build automation for Rust/`pgrx` PostgreSQL extensions targeting the PGDG (`/usr/pgsql-NN`) filesystem layout. From an upstream source archive, it produces a deterministic `vendor/` archive, packages a series-versioned `cargo-pgrxNNN` build tool RPM, builds extension RPMs (including `-debuginfo` and `-debugsource`), runs `rpmlint` across `.spec` + `.src.rpm` + binary RPMs, and executes a `mock` chroot PostgreSQL smoke test.

Reference validation target: **postgresql_anonymizer 3.2.2** (`anon`, `pgrx 0.19.1` — pinned to the initial PGDG Wiki reference version strictly for pipeline validation).

> **Security Note:** The pinned `3.2.2` / `pgrx 0.19.1` validation target does not include the 12 CVE fixes in [`postgresql_anonymizer 3.3.0` CHANGELOG.md](https://gitlab.com/dalibo/postgresql_anonymizer/-/blob/3.3.0/CHANGELOG.md) or the `pgrx 0.19.4` (`CVE-2026-6460`) patch; packages intended for production repositories should target `postgresql_anonymizer >= 3.3.0` and `pgrx >= 0.19.4`.

## Architecture Flow

```text
prepare (source + Cargo.lock patch + deterministic vendor.tar.xz + SPDX license audit + MSRV)
  └─▶ cargo-pgrxNNN (series-scoped build tool RPM + debuginfo/debugsource)
        └─▶ localrepo (createrepo_c + chained mock cfg with PGDG repos)
              └─▶ mock --rebuild (extension RPM + debuginfo/debugsource under /usr/pgsql-NN)
                    └─▶ rpmlint (.spec + .src.rpm + RPMs; raw log: rpmlint-raw.log)
                          └─▶ chroot smoke test (initdb as postgres + multi-statement SQL check)
```

## Requirements

- [Podman](https://podman.io/) or Docker (`--privileged` for `mock` chroot execution)
- Python 3.11+ (only if running `make test` directly on the host)

Under rootless Podman, if `/var/cache/mock` on the host is not writable, the `Makefile` automatically falls back to `.cache/mock` inside the repository.

## Quick Start

```bash
# 1. Build the builder container image and check required packaging tools
make build-image
make doctor

# 2. Run unit tests (30/30)
make test

# 3. Fetch sources, build deterministic vendor tarball, and write out/build-meta.json
make prepare

# 4. Run a live build + rpmlint + chroot smoke test for a single target
podman run --rm --privileged \
  -e PYTHONUNBUFFERED=1 \
  -v "$(pwd):/workspace:Z" \
  -v "$(pwd)/.cache/mock:/var/cache/mock" \
  -w /workspace \
  pgrx-rpm-builder:latest \
  pgrx-builder build \
    --config configs/postgresql_anonymizer.yaml \
    --meta out/build-meta.json \
    --distro fedora-45 \
    --pg 18 \
    --workdir work/fedora-45-pg18 \
    --smoke-test

# Or run the full distro × PG matrix (fc45, al2023, sles-16 × pg17, pg18):
DRY_RUN=1 make pipeline
make pipeline
```

| Command | Description |
| --- | --- |
| `pgrx-builder doctor` | Verifies `mock`, `cargo`, `rpmbuild`, `createrepo_c`, `spectool`, and `rpmlint` |
| `pgrx-builder prepare` | Downloads source + builds `vendor.tar.xz` + computes SPDX license & effective MSRV + writes `build-meta.json` |
| `pgrx-builder build` | Runs `cargo-pgrxNNN` → `localrepo` → extension RPM → `rpmlint` → smoke test |
| `pgrx-builder test` | Validates built RPMs in a `mock` chroot with `CREATE EXTENSION` and SQL function calls |
| `pgrx-builder pipeline` | Runs `prepare` once, then executes the MSRV-gated `distro × PG` build/smoke matrix |

## Verified Live Build Matrix (`postgresql_anonymizer` 3.2.2)

| Distro | PostgreSQL | Status | Produced Packages & Verification |
| --- | --- | --- | --- |
| `fedora-45` | `pg17`, `pg18` | Passed | `postgresql_anonymizer_{17,18}-3.2.2-1PGDG.fc45.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` and 4-function smoke test passed |
| `al2023` | `pg17`, `pg18` | Passed | `postgresql_anonymizer_{17,18}-3.2.2-1PGDG.amzn2023.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` and 4-function smoke test passed |
| `sles-16` (`leap-16` proxy) | `pg17`, `pg18` | Passed | `postgresql_anonymizer_{17,18}-3.2.2-1PGDG.suse.lp160.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` and 4-function smoke test passed |

Additional verified third-party target (`configs/pg_deltax.yaml` — not an official PGDG repository package; built for the `/usr/pgsql-NN` PGDG layout using a `0.1.<date>git<sha>` pre-release tag to avoid NEVRA conflicts with any future official package):

| Distro | PostgreSQL | Status | Produced Packages & Verification |
| --- | --- | --- | --- |
| `el9` | `pg18` | Passed | `cargo-pgrx017-0.17.0-0.1.el9.x86_64.rpm` + `pg_deltax_18-0.2.1-0.1.20260813git33151a6.el9.x86_64.rpm` (including `-debuginfo`/`-debugsource`), `rpmlint` and 7-partition columnar compression smoke test passed |

> **EL9 / EL10 Note:** RHEL / AlmaLinux 9.9 and 10.3 `AppStream` repositories ship `rust 1.97.1` (`>= 1.96` MSRV), so `mock-configs/el9.cfg` and `mock-configs/el10.cfg` are pre-configured with PGDG repositories (matching `rhel9.9` and `rhel10.3` packages exist in the live PGDG yum repository). They are omitted from the default 3-distro `postgresql_anonymizer` matrix and can be invoked via `--distros el9,el10`.

## PGDG `pgdg-rpms` Wiki Alignment Summary

- **PGDG target environment:** All `mock` profiles configure official PGDG repositories (`pgdg-common`, `pgdg17`, `pgdg18`, `/usr/pgsql-NN`) and exclude distro-shipped `postgresql*` packages via `excludepkgs=postgresql*`.
- **Series-versioned build tool:** `cargo-pgrx019` (`/usr/bin/cargo-pgrx-0.19`) or `cargo-pgrx017` (`/usr/bin/cargo-pgrx-0.17`) is packaged separately and pinned via `BuildRequires: cargo-pgrxNNN = X.Y.Z`.
- **Deterministic `vendor/` and PGDG `rust-sources` URL convention:** Built with `tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner | xz -T0 -6`; mismatched `Cargo.lock` package versions (e.g., `anon` `3.2.0-dev` → `3.2.2`) are patched in `%prep` via `sed`. The generated `postgresql_anonymizer-3.2.2-vendor.tar.xz` (`ea17f934...`, 30 MB) and `cargo-pgrx-0.19.1-vendor.tar.xz` (`8bc326da...`, 36 MB) match the live files on PGDG's `rust-sources` server **bit-for-bit (`sha256sum`)**. *(Starting with `3.3.0`, PGDG's `anon-vendor.sh` uses `cargo-vendor-filterer` to retain Linux crates only (~12.6 MB) and appends `-pgrx%{pgrx_version}` when `pgrx` is bumped in `Cargo.lock`; PGDG's `cargo-pgrx019.spec` also orders `Source1=LICENSE` / `Source2=vendor` whereas this tool emits `Source1=vendor` / `Source2=LICENSE`.)*
- **Dynamic MSRV gate:** Computes the effective MSRV across crate + vendored dependencies + `pgrx` floor and queries the live Rust version in each `mock` profile via `dnf repoquery` (older targets like `sles-15` are automatically marked `skipped (MSRV)`).
- **PGDG-style spec & debuginfo:** `<extname>_%{pgmajorversion}` naming, configurable `release_tag` (default `1PGDG`) + deterministic `changelog_date` / `packager` `%changelog`, optional `upgrade_note` in `%description`, and `-debuginfo`/`-debugsource` generation via `CARGO_PROFILE_RELEASE_DEBUG=2` + `CARGO_PROFILE_RELEASE_STRIP=none`.
- **Upstream data & licenses:** Installs `extra_data_files` (e.g., `data/*.csv`, `data/en_US/fake/*.csv`) into `%{pginstdir}/share/extension/<ext>`; combines offline `cargo tree` SPDX expressions with root `LICENSE*` inference into a complete SPDX `License:` header.

## `rpmlint` Scope and Known Benign Findings

- **Project allowlist (`mock_ops.py`):** The three items noted on the PGDG Wiki (`no-soname`, `spelling-error`, `crypto-policy-non-compliance-openssl`) plus `files-duplicated-waste` restricted strictly to `-debugsource` subpackages (Fedora 45 hardlinks 14 identical files by inode in `cargo-pgrx019-debugsource`, whereas `al2023` and `leap-16` leave separate inodes).
- **Benign Rust/PGDG findings filtered by system `fedora.toml`:**
  - `wrong-script-end-of-line-encoding` (CRLF line endings in some vendored crate `.rs` sources inside `-debugsource`),
  - `missing-hash-section` (Rust `cdylib` `.so` carrying `DT_GNU_HASH` without legacy SysV `DT_HASH`),
  - `non-versioned-file-in-library-package` (`/usr/lib/.build-id` symbol directories) and `no-binary` (source-only `-debugsource` subpackage),
  - `non-standard-dir-in-usr` (`/usr/pgsql-NN` PGDG installation prefix),
  - `unstripped-binary-or-object` and `dangling-relative-symlink` (`-debuginfo` `.debug` and `.build-id` layout),
  - `no-signature`, `no-packager-tag`, `no-group-tag`, `no-buildroot-tag` (unsigned local `mock` output and deprecated RPM tags).

## External Dependencies

- **Uploading vendor archives for new upstream versions:** Reference `3.2.2` and `0.19.1` vendor archives are already hosted on `download.postgresql.org/pub/repos/yum/rust-sources/` (HTTP 200, identical SHA-256); publishing `*-vendor.tar.xz` archives to PGDG infrastructure for new extensions or versions requires PGDG repository access.
- **Commercial SLES 16 repositories:** Due to SUSE subscription restrictions, `mock-configs/sles-16.cfg` uses publicly accessible `opensuse-leap-16.0` + PGDG `leap-16.0` repositories as a proxy; validation against a subscribed SLES 16 build host is an external step.
