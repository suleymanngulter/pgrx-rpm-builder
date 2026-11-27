"""SRPM creation, chained mock configs, localrepo, rebuilds, and rpmlint."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

RPMLINT_ALLOW_SUBSTRINGS = (
    "no-soname",
    "crypto-policy-non-compliance-openssl",
    "spelling-error",
)


class RpmlintError(RuntimeError):
    """Raised when rpmlint reports issues that are not on the allowlist."""


class MockError(RuntimeError):
    """Raised when mock fails; the message includes captured logs."""


def build_srpm(spec_path: str | Path, sources_dir: str | Path, output_dir: str | Path) -> Path:
    """Build a source RPM with ``rpmbuild -bs``."""
    spec_path = Path(spec_path).resolve()
    sources_dir = Path(sources_dir).resolve()
    output_dir = Path(output_dir).resolve()
    output_dir.mkdir(parents=True, exist_ok=True)

    cmd = [
        "rpmbuild",
        "-bs",
        "--define",
        f"_sourcedir {sources_dir}",
        "--define",
        f"_srcrpmdir {output_dir}",
        "--define",
        f"_rpmdir {output_dir}",
        "--define",
        f"_specdir {spec_path.parent}",
        str(spec_path),
    ]
    result = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise subprocess.CalledProcessError(result.returncode, cmd, stderr=detail)

    stem = spec_path.stem
    matching = sorted(output_dir.glob(f"{stem}-*.src.rpm"))
    if matching:
        return matching[-1]
    srpms = sorted(output_dir.glob("*.src.rpm"))
    if not srpms:
        raise FileNotFoundError(f"rpmbuild -bs produced no SRPM in {output_dir}")
    return srpms[-1]


def generate_chained_mock_cfg(
    base_cfg_path: str | Path,
    localrepo_dir: str | Path,
    root_name: str,
    output_cfg_path: str | Path,
) -> Path:
    """Write a mock cfg that includes ``base_cfg_path`` and a file:// local repo."""
    base_cfg_path = Path(base_cfg_path).resolve()
    localrepo_dir = Path(localrepo_dir).resolve()
    output_cfg_path = Path(output_cfg_path)
    output_cfg_path.parent.mkdir(parents=True, exist_ok=True)
    repo = localrepo_dir.as_posix()
    content = (
        f"include('{base_cfg_path.as_posix()}')\n"
        f"config_opts['root'] = '{root_name}'\n"
        "config_opts['dnf.conf'] += \"\"\"\n"
        "\n"
        "[localpgrx]\n"
        "name=localpgrx\n"
        f"baseurl=file://{repo}\n"
        "gpgcheck=0\n"
        "enabled=1\n"
        '"""\n'
        "config_opts['plugin_conf']['bind_mount_enable'] = True\n"
        f"config_opts['plugin_conf']['bind_mount_opts']['dirs'].append(('{repo}', '{repo}'))\n"
        "config_opts['isolation'] = 'simple'\n"
    )
    output_cfg_path.write_text(content, encoding="utf-8")
    return output_cfg_path


def ensure_localrepo(rpm_paths: list[str | Path], localrepo_dir: str | Path) -> Path:
    """Copy binary RPMs into ``localrepo_dir`` and run ``createrepo_c``."""
    localrepo_dir = Path(localrepo_dir)
    localrepo_dir.mkdir(parents=True, exist_ok=True)
    copied: list[Path] = []
    for rpm in rpm_paths:
        src = Path(rpm)
        if src.name.endswith(".src.rpm"):
            continue
        dest = localrepo_dir / src.name
        if src.resolve() != dest.resolve():
            shutil.copy2(src, dest)
        copied.append(dest)
    if not copied and not any(localrepo_dir.glob("*.rpm")):
        raise FileNotFoundError(f"No binary RPMs to publish in {localrepo_dir}")
    result = subprocess.run(
        ["createrepo_c", str(localrepo_dir)],
        check=False,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip()
        raise subprocess.CalledProcessError(result.returncode, ["createrepo_c"], stderr=detail)
    return localrepo_dir


def run_mock_rebuild(mock_cfg: str | Path, srpm_path: str | Path, result_dir: str | Path) -> list[Path]:
    """Rebuild an SRPM with mock and return binary RPMs from the result dir."""
    result_dir = Path(result_dir)
    result_dir.mkdir(parents=True, exist_ok=True)
    for stale_rpm in result_dir.glob("*.rpm"):
        stale_rpm.unlink()
    cmd = [
        "mock",
        "-r",
        str(Path(mock_cfg).resolve()),
        "--isolation",
        "simple",
        "--resultdir",
        str(result_dir.resolve()),
        "--rebuild",
        str(Path(srpm_path).resolve()),
    ]
    result = subprocess.run(cmd, check=False, capture_output=True, text=True)
    if result.returncode != 0:
        raise MockError(_mock_failure_detail(cmd, result, result_dir))
    return binary_rpms_in(result_dir)


def _mock_failure_detail(
    cmd: list[str],
    result: subprocess.CompletedProcess[str],
    result_dir: Path,
) -> str:
    chunks = [
        f"Command {cmd} returned non-zero exit status {result.returncode}.",
        (result.stderr or "").strip(),
        (result.stdout or "").strip(),
    ]
    for log_path in sorted(result_dir.glob("*.log")):
        text = log_path.read_text(encoding="utf-8", errors="replace")
        tail = text[-4000:] if len(text) > 4000 else text
        chunks.append(f"----- {log_path.name} -----\n{tail}")
    return "\n".join(chunk for chunk in chunks if chunk)


def binary_rpms_in(directory: str | Path) -> list[Path]:
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(
        path
        for path in directory.glob("*.rpm")
        if not path.name.endswith(".src.rpm")
    )


def find_cached_rpms(repo_dir: str | Path, name: str, version: str) -> list[Path]:
    """Return binary RPMs matching ``name-version-`` in ``repo_dir``."""
    prefix = f"{name}-{version}-"
    return [path for path in binary_rpms_in(repo_dir) if path.name.startswith(prefix)]


def filter_rpmlint_output(output: str) -> list[str]:
    """Drop allowlisted rpmlint findings; return leftover issue lines."""
    leftover: list[str] = []
    for raw in output.splitlines():
        line = raw.strip()
        if not line or _is_noise(line):
            continue
        if not _is_issue_line(line):
            continue
        if _is_allowlisted(line):
            continue
        leftover.append(line)
    return leftover


def run_rpmlint_filtered(
    rpm_paths: list[str | Path],
    raw_log_path: str | Path | None = None,
) -> list[str]:
    """Run rpmlint on specs/SRPMs/RPMs, optionally write full raw output, and raise on unallowlisted errors."""
    paths = [str(Path(path)) for path in rpm_paths]
    if not paths:
        raise FileNotFoundError("No RPMs given to rpmlint")
    result = subprocess.run(
        ["rpmlint", *paths],
        check=False,
        capture_output=True,
        text=True,
    )
    raw_parts = [part for part in (result.stdout, result.stderr) if part]
    raw_output = "\n".join(raw_parts)
    if raw_log_path is not None:
        log_file = Path(raw_log_path)
        log_file.parent.mkdir(parents=True, exist_ok=True)
        log_file.write_text(raw_output + ("\n" if raw_output and not raw_output.endswith("\n") else ""), encoding="utf-8")
    leftover = filter_rpmlint_output(raw_output)
    errors = [line for line in leftover if _is_error_line(line)]
    if errors:
        raise RpmlintError("rpmlint reported errors:\n" + "\n".join(errors))
    return leftover


def _is_noise(line: str) -> bool:
    lowered = line.lower()
    return lowered.startswith("rpmlint:") or lowered.startswith("checking:") or lowered.startswith("=")


def _is_issue_line(line: str) -> bool:
    return ": E:" in line or ": W:" in line or ": E " in line or ": W " in line


def _is_error_line(line: str) -> bool:
    return ": E:" in line or line.startswith("E:")


def _is_allowlisted(line: str) -> bool:
    if any(token in line for token in RPMLINT_ALLOW_SUBSTRINGS):
        return True
    pkg_part = line.split(":", 1)[0]
    if "files-duplicated-waste" in line and "-debugsource" in pkg_part:
        return True
    return False
