# pgrx-rpm-builder

PGDG uyumlu, çevrimdışı `mock` tabanlı Rust/`pgrx` PostgreSQL eklentisi RPM otomasyonu. Kaynak arşivinden deterministik `vendor/` arşivi üretir, seri bazlı `cargo-pgrxNNN` derleme aracını paketler, eklenti RPM'lerini (`-debuginfo` / `-debugsource` dahil) oluşturur, `rpmlint` ve chroot PostgreSQL smoke testinden geçirir.

İlk hedef eklenti: **postgresql_anonymizer 3.2.2** (`anon`).

## Mimari Akış

```text
prepare (kaynak + Cargo.lock yaması + deterministik vendor.tar.xz + SPDX lisans denetimi + MSRV)
  └─▶ cargo-pgrxNNN (seri bazlı derleme aracı RPM'i)
        └─▶ localrepo (createrepo_c + chained mock cfg)
              └─▶ mock --rebuild (eklenti RPM + debuginfo/debugsource)
                    └─▶ rpmlint (filtrelenmiş kalite kontrolü)
                          └─▶ chroot smoke test (postgres kullanıcısı ile initdb + CREATE EXTENSION)
```

## Gereksinimler

- [Podman](https://podman.io/) veya Docker (mock chroot için `--privileged`)
- Python 3.11+ (yalnızca host üzerinde `make test` çalıştırılacaksa)

Rootless Podman'da host `/var/cache/mock` yazılamıyorsa `Makefile` otomatik olarak proje içi `.cache/mock` dizinini kullanır.

## Hızlı Başlangıç

```bash
# 1. Konteyner imajını oluştur ve araçları kontrol et
make build-image
make doctor

# 2. Birim testlerini çalıştır (27/27)
make test

# 3. Kaynakları indir, vendor tarball ve out/build-meta.json üret
make prepare

# 4. Tek bir hedef için canlı build + rpmlint + smoke test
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
    --pg 17 \
    --workdir work \
    --smoke-test

# Veya tüm distro × PG matrisi için:
DRY_RUN=1 make pipeline
make pipeline
```

| Komut | İşlev |
| --- | --- |
| `pgrx-builder doctor` | `mock`, `cargo`, `rpmbuild`, `createrepo_c`, `spectool`, `rpmlint` kontrolü |
| `pgrx-builder prepare` | Kaynak + `vendor.tar.xz` + SPDX & efektif MSRV + `build-meta.json` |
| `pgrx-builder build` | `cargo-pgrxNNN` → `localrepo` → eklenti RPM → `rpmlint` → smoke test |
| `pgrx-builder test` | Üretilen RPM'leri mock chroot'ta `CREATE EXTENSION` ile doğrular |
| `pgrx-builder pipeline` | `prepare` bir kez, ardından MSRV kapılı `distro × PG` matrisi |

## Doğrulanmış Canlı Test Matrisi (`postgresql_anonymizer` 3.2.2)

| Dağıtım | PostgreSQL | Durum | Üretilen Paketler ve Doğrulama |
| --- | --- | --- | --- |
| `fedora-45` | `pg17` | Geçti | `postgresql_anonymizer_17-3.2.2-1.fc45.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` ve `CREATE EXTENSION` / `SELECT anon.init()` smoke test geçti |
| `al2023` | `pg17` | Geçti | `postgresql_anonymizer_17-3.2.2-1.amzn2023.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` ve smoke test geçti |
| `sles-16` | `pg18` | Yapılandırıldı | `mock-configs/sles-16.cfg` + `DRY_RUN=1` doğrulandı |

## PGDG `pgdg-rpms` Wiki (17/17 Kural) Uyum Özeti

- **Seri bazlı derleme aracı:** `cargo-pgrx019` (`/usr/bin/cargo-pgrx-0.19`) ayrı paketlenir ve `BuildRequires: cargo-pgrx019 = 0.19.1` ile sabitlenir.
- **Deterministik `vendor/`:** `tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner | xz -T0 -6`; sürüm uyumsuzluğu olan `Cargo.lock` (`anon` `3.2.0-dev` → `3.2.2`) `%prep` içinde `sed` ile yamalanır.
- **Efektif MSRV kapısı:** `Cargo.toml`, `vendor/*/Cargo.toml` ve `pgrx >= 0.19` (`1.96`) tabanı taranır; `el8`/`el9`/`el10`/`sles-15` otomatik `skipped (MSRV)` olarak atlanır.
- **PGDG spec & debuginfo:** `postgresql_anonymizer_%{pgmajorversion}` adlandırması, `Provides: postgresql%{pgmajorversion}-anonymizer`, tam `Source0:` URL'i, `CARGO_PROFILE_RELEASE_DEBUG=2` + `STRIP=none` ile `-debuginfo`/`-debugsource` üretimi.
- **Upstream veri ve lisanslar:** `extra_data_files` (`data/*.csv`) açık dosya listesiyle kurulur; çevrimdışı `cargo tree` ile normalize edilmiş tekil SPDX `License:` ifadesi, `URL:` ana sayfası ve otomatik `%license` (`LICENSE.md`) üretilir.
- **Kalite ve smoke test:** `rpmlint` bilinen Rust/pgrx istisnaları (`no-soname`, `spelling-error`, `crypto-policy-non-compliance-openssl`, `files-duplicated-waste`) dışında katıdır; smoke test chroot içinde `postgres` kullanıcısı ile çalışır.
