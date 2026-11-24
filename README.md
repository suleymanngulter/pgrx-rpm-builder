# pgrx-rpm-builder

Rust/pgrx tabanlı PostgreSQL eklentilerini her makinede aynı şekilde RPM olarak paketleyen, vendor tarball üreten ve `mock` ile derleyip smoke test eden taşınabilir otomasyon aracı.

İlk hedef eklenti: **postgresql_anonymizer 3.x**.

## Gereksinimler

- [Podman](https://podman.io/) veya Docker
- Privileged container (mock chroot için)
- Python 3.11+ (yalnızca host’ta `pytest` çalıştıracaksanız)

Rootless Podman’da host `/var/cache/mock` çoğu zaman yazılamaz; `make` o durumda proje içi `.cache/mock` kullanır. Yazılabilir bir sistem cache’i için: `MOCK_CACHE=/var/cache/mock make pipeline`.

## Hızlı başlangıç

```bash
make build-image
make doctor
make test
DRY_RUN=1 make pipeline
make pipeline
```

Varsayılan config: `configs/postgresql_anonymizer.yaml`. Özel YAML:

```bash
make pipeline CONFIG=configs/postgresql_anonymizer.yaml WORKDIR=work
```

Host CLI (editable kurulum):

```bash
pip install -e ".[dev]"
pgrx-builder pipeline --config configs/postgresql_anonymizer.yaml --workdir ./work --dry-run
```

Komutlar:

| Komut | İş |
| --- | --- |
| `pgrx-builder doctor` | mock, cargo, rpmbuild, createrepo_c, spectool, rpmlint |
| `pgrx-builder prepare` | kaynak + vendor + SPDX `build-meta.json` |
| `pgrx-builder build` | `cargo-pgrxNNN` → localrepo → eklenti RPM → rpmlint → smoke test |
| `pgrx-builder test` | mevcut RPM’leri mock chroot’ta `CREATE EXTENSION` |
| `pgrx-builder pipeline` | prepare bir kez, ardından distro × PG matrisi |

## Yeni bir pgrx eklentisi eklemek

Yalnızca `configs/` altına bir YAML koyun. Şablon:

```yaml
name: my_extension
version: "1.0.0"
source_url: https://example.com/my_extension-1.0.0.tar.gz
# local_source: /path/to/tarball-or-crate
pg_versions: [17, 18]
distros:
  - fedora-45
  - al2023
  - sles-16
shared_preload_libraries:
  - myext
smoke_test_sql: "CREATE EXTENSION IF NOT EXISTS myext CASCADE;"
```

Sonra:

```bash
pgrx-builder pipeline --config configs/my_extension.yaml --workdir ./work
```

## Bilinen notlar

**MSRV.** Her dağıtımın Rust sürümü `DISTRO_RUST_VERSIONS` haritasında tutulur (ör. Fedora 45 / AL2023 / SLES 16 → 1.98, el9/el10 → 1.92, SLES 15 → 1.77). Paketin `rust-version` değeri dağıtım Rust’undan büyükse o hücre `skipped (MSRV)` olur; diğer kombinasyonlar devam eder.

**postgresql_anonymizer 1.x → 3.x.** 1.x C/SQL tabanlıydı; 3.x pgrx/Rust. RPM adı ve kurulum düzeni PGDG 3.x paketleridir. 1.x’ten yükseltme drop-in değildir: yedek alın, uzantıyı `DROP EXTENSION` / `CREATE EXTENSION` ile taşıyın ve `anon` için `shared_preload_libraries` ayarını doğrulayın.

**Smoke test.** Derleme sonrası mock chroot’ta geçici bir cluster ayağa kalkar, `shared_preload_libraries` yazılır ve YAML’daki SQL çalışır. Atlamak için `--no-smoke-test`.
