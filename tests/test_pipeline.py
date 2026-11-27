import json
from pathlib import Path

import yaml

from pgrx_builder.pipeline import check_distro_msrv, run_pipeline

MIN_CONFIG = {
    "name": "postgresql_anonymizer",
    "version": "3.2.2",
    "source_url": "https://example.invalid/postgresql_anonymizer-3.2.2.tar.gz",
    "pg_versions": [17],
    "distros": ["fedora-45", "el9", "sles-15"],
    "shared_preload_libraries": ["anon"],
    "smoke_test_sql": "SELECT 1;",
}


def test_check_distro_msrv_passes_modern_distros() -> None:
    for distro in ("fedora-43", "fedora-44", "fedora-45", "al2023", "sles-16", "el9", "el10"):
        decision = check_distro_msrv(distro, "1.96")
        assert decision.skipped is False
        assert decision.status == "ok"


def test_check_distro_msrv_dynamic_repoquery_overrides_fallback(monkeypatch) -> None:
    monkeypatch.setattr(
        "pgrx_builder.pipeline.query_mock_rust_version",
        lambda distro, mock_cfg=None: "1.92.0" if distro == "el9" else "1.99.1",
    )
    el9 = check_distro_msrv("el9", "1.96", dynamic=True)
    assert el9.skipped is True
    assert el9.distro_rust == "1.92.0"
    assert el9.reason == "skipped (MSRV)"

    fc45 = check_distro_msrv("fedora-45", "1.96", dynamic=True)
    assert fc45.skipped is False
    assert fc45.distro_rust == "1.99.1"


def test_check_distro_msrv_sles15_skips_under_1_96() -> None:
    sles15 = check_distro_msrv("sles-15", "1.96")
    assert sles15.skipped is True
    assert sles15.reason == "skipped (MSRV)"
    assert sles15.distro_rust == "1.94"


def test_run_pipeline_dry_run_writes_summary(tmp_path: Path) -> None:
    config_path = tmp_path / "ext.yaml"
    config_path.write_text(yaml.safe_dump(MIN_CONFIG), encoding="utf-8")
    workdir = tmp_path / "work"
    builds: list[tuple[str, int]] = []

    def fake_prepare(cfg: Path, outdir: Path) -> dict:
        outdir.mkdir(parents=True, exist_ok=True)
        meta = {
            "name": "postgresql_anonymizer",
            "version": "3.2.2",
            "pgrx_version": "0.19.1",
            "pgrx_series": "0.19",
            "cargo_pgrx_pkg": "cargo-pgrx019",
            "msrv": "1.96",
            "spdx_license": "MIT AND PostgreSQL",
            "license_breakdown": {"MIT": 1, "PostgreSQL": 1},
            "lockfile_patched": False,
            "vendor_tarball": "postgresql_anonymizer-3.2.2-vendor.tar.xz",
            "spec_license_comment": "# MIT AND PostgreSQL\n",
        }
        (outdir / "build-meta.json").write_text(json.dumps(meta) + "\n", encoding="utf-8")
        (outdir / meta["vendor_tarball"]).write_bytes(b"")
        return meta

    def fake_build(config_path, meta_path, distro, pg_version, workdir, **kwargs):
        builds.append((distro, int(pg_version)))
        Path(workdir).mkdir(parents=True, exist_ok=True)

    summary = run_pipeline(
        config_path,
        workdir,
        dry_run=True,
        smoke_test=True,
        prepare_fn=fake_prepare,
        build_fn=fake_build,
    )

    summary_path = workdir / "summary.json"
    assert summary_path.is_file()
    on_disk = json.loads(summary_path.read_text(encoding="utf-8"))
    assert on_disk == summary
    assert summary["passed"] == 2
    assert summary["skipped"] == 1
    assert summary["failed"] == 0
    statuses = {(item["distro"], item["pg"], item["status"]) for item in summary["results"]}
    assert ("fedora-45", 17, "passed") in statuses
    assert ("el9", 17, "passed") in statuses
    assert ("sles-15", 17, "skipped") in statuses
    assert builds == [("fedora-45", 17), ("el9", 17)]
