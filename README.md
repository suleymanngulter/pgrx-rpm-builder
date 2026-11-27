# pgrx-rpm-builder

PGDG uyumlu, çevrimdışı `mock` tabanlı Rust/`pgrx` PostgreSQL eklentisi RPM otomasyonu. Kaynak arşivinden deterministik `vendor/` arşivi üretir, seri bazlı `cargo-pgrxNNN` derleme aracını paketler, eklenti RPM'lerini (`-debuginfo` / `-debugsource` dahil) `/usr/pgsql-NN` PGDG düzeninde oluşturur, `rpmlint` (`.spec` + `.src.rpm` + ikili RPM'ler) ve chroot PostgreSQL smoke testinden geçirir.

Referans hedef eklenti: **postgresql_anonymizer 3.2.2** (`anon`, `pgrx 0.19.1` — PGDG Wiki'nin ilk referans sürümü olarak bilerek sabitlenmiştir).

## Mimari Akış

```text
prepare (kaynak + Cargo.lock yaması + deterministik vendor.tar.xz + SPDX lisans denetimi + MSRV)
  └─▶ cargo-pgrxNNN (seri bazlı derleme aracı RPM'i + debuginfo/debugsource)
        └─▶ localrepo (createrepo_c + PGDG depolu chained mock cfg)
              └─▶ mock --rebuild (eklenti RPM + debuginfo/debugsource, /usr/pgsql-NN)
                    └─▶ rpmlint (.spec + .src.rpm + RPM'ler; ham log: rpmlint-raw.log)
                          └─▶ chroot smoke test (postgres kullanıcısı ile initdb + çoklu SQL çağrısı)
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

# 2. Birim testlerini çalıştır (29/29)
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
    --pg 18 \
    --workdir work/fedora-45-pg18 \
    --smoke-test

# Veya tüm distro × PG matrisi için (fc45, al2023, sles-16 × pg17, pg18):
DRY_RUN=1 make pipeline
make pipeline
```

| Komut | İşlev |
| --- | --- |
| `pgrx-builder doctor` | `mock`, `cargo`, `rpmbuild`, `createrepo_c`, `spectool`, `rpmlint` kontrolü |
| `pgrx-builder prepare` | Kaynak + `vendor.tar.xz` + SPDX & efektif MSRV + `build-meta.json` |
| `pgrx-builder build` | `cargo-pgrxNNN` → `localrepo` → eklenti RPM → `rpmlint` → smoke test |
| `pgrx-builder test` | Üretilen RPM'leri mock chroot'ta `CREATE EXTENSION` ve fonksiyon çağrılarıyla doğrular |
| `pgrx-builder pipeline` | `prepare` bir kez, ardından dinamik MSRV kapılı `distro × PG` matrisi |

## Doğrulanmış Canlı PGDG Test Matrisi (`postgresql_anonymizer` 3.2.2)

| Dağıtım | PostgreSQL | Durum | Üretilen Paketler ve Doğrulama |
| --- | --- | --- | --- |
| `fedora-45` | `pg17`, `pg18` | Geçti | `postgresql_anonymizer_{17,18}-3.2.2-1PGDG.fc45.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` ve 4 fonksiyonlu smoke test geçti |
| `al2023` | `pg17`, `pg18` | Geçti | `postgresql_anonymizer_{17,18}-3.2.2-1PGDG.amzn2023.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` ve 4 fonksiyonlu smoke test geçti |
| `sles-16` (`leap-16` vekil) | `pg17`, `pg18` | Geçti | `postgresql_anonymizer_{17,18}-3.2.2-1PGDG.suse.lp160.x86_64.rpm` + `-debuginfo`/`-debugsource`, `rpmlint` ve 4 fonksiyonlu smoke test geçti |

> **EL9 / EL10 Notu:** RHEL / AlmaLinux 9.9 ve 10.3 `AppStream` depoları `rust 1.97.1` (`>= 1.96` MSRV) sunduğundan `mock-configs/el9.cfg` ve `mock-configs/el10.cfg` PGDG depolarıyla hazır yapılandırılmıştır (canlı PGDG deposunda da `rhel9.9` ve `rhel10.3` paketleri mevcuttur). Varsayılan 3 dağıtımlı matris dışında tutulmuş olup `--distros el9,el10` ile doğrudan çalıştırılabilir.

## PGDG `pgdg-rpms` Wiki Uyum Özeti

- **PGDG hedef ortamı:** Tüm mock profilleri resmi PGDG depolarını (`pgdg-common`, `pgdg17`, `pgdg18`, `/usr/pgsql-NN`) kullanır ve dağıtımın vanilya `postgresql*` paketlerini `excludepkgs=postgresql*` ile dışlar.
- **Seri bazlı derleme aracı:** `cargo-pgrx019` (`/usr/bin/cargo-pgrx-0.19`) ayrı paketlenir ve `BuildRequires: cargo-pgrx019 = 0.19.1` ile sabitlenir.
- **Deterministik `vendor/`:** `tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner | xz -T0 -6`; sürüm uyumsuzluğu olan `Cargo.lock` (`anon` `3.2.0-dev` → `3.2.2`) `%prep` içinde `sed` ile yamalanır.
- **Dinamik MSRV kapısı:** Efektif MSRV (`1.96`) hesaplanır ve mock profili üzerinden `dnf repoquery` ile canlı Rust sürümü sorgulanır (`sles-15` gibi eski hedefler otomatik `skipped (MSRV)` olarak atlanır).
- **PGDG spec & debuginfo:** `postgresql_anonymizer_%{pgmajorversion}` adlandırması, `Release: 1PGDG%{?dist}` + uyumlu `%changelog`, `%description` içinde 1.x'ten yerinde yükseltme olmadığı notu, `CARGO_PROFILE_RELEASE_DEBUG=2` + `STRIP=none` ile `-debuginfo`/`-debugsource` üretimi.
- **Upstream veri ve lisanslar:** `extra_data_files` (`data/*.csv`, `data/en_US/fake/*.csv`) `%{pginstdir}/share/extension/anon` altına kurulur; çevrimdışı `cargo tree` + kök `LICENSE.md` (`PostgreSQL`) çıkarımıyla tam SPDX `License:` ifadesi üretilir.
- **Kalite ve smoke test:** `rpmlint` `.spec`, `.src.rpm` ve ikili RPM'leri birlikte tarar (`no-soname`, `spelling-error`, `crypto-policy-non-compliance-openssl` ve yalnızca `-debugsource` için `files-duplicated-waste` istisnası); smoke test `postgres` kullanıcısı ile `anon.init()`, `anon.fake_first_name()`, `anon.partial()` ve `anon.hash()` çalıştırır.

## Dış Bağımlılıklar ve Bilinen Sınırlar

- **`Source1` vendor arşivi yüklemesi / nihai URL:** Üretilen `*-vendor.tar.xz` arşivlerinin PGDG altyapısına yüklenmesi ve kesin `Source1` URL yolunun (`vendor_base_url`) PGDG maintainer'ı tarafından teyit edilmesi dış bağımlılıktır.
- **Ticari SLES 16 depoları:** SUSE abonelik kısıtı nedeniyle `mock-configs/sles-16.cfg` açık erişimli `opensuse-leap-16.0` + PGDG `leap-16.0` havuzlarını vekil olarak kullanır; gerçek SLES 16 build sunucusunda doğrulama dış bağımlılıktır.
- **Üst akış sürüm ilerlemesi:** Konfigürasyon Wiki referans sürümü olan `3.2.2` (`pgrx 0.19.1`) üzerinde sabitlenmiştir; canlı PGDG deposunda daha yeni `3.3.0` (`pgrx 0.19.4`/`0.19.5`) sürümü bulunmaktadır.
