"""Tests for scripts/check_line_counts.py thresholds (warn >500, error >=1000)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "scripts" / "check_line_counts.py"


def _run_checker(target: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(SCRIPT), str(target)],
        text=True,
        capture_output=True,
        timeout=10,
    )


def test_line_count_ok_at_500(tmp_path: Path) -> None:
    sample = tmp_path / "ok.py"
    sample.write_text("# line\n" * 500, encoding="utf-8")
    proc = _run_checker(sample)
    assert proc.returncode == 0
    assert proc.stderr == ""


def test_line_count_warns_above_500_but_exits_zero(tmp_path: Path) -> None:
    sample = tmp_path / "warn.py"
    sample.write_text("# line\n" * 501, encoding="utf-8")
    proc = _run_checker(sample)
    assert proc.returncode == 0
    assert "WARNING:" in proc.stderr
    assert "501" in proc.stderr


def test_root_path_containing_skip_dir_still_checks_files(tmp_path: Path) -> None:
    build_dir = tmp_path / "build"
    build_dir.mkdir()
    sample = build_dir / "sample.py"
    sample.write_text("# line\n" * 501, encoding="utf-8")
    proc = _run_checker(build_dir)
    assert proc.returncode == 0
    assert "Checked 1 files" in proc.stdout
    assert "WARNING:" in proc.stderr


def test_skip_dir_below_root_is_still_skipped(tmp_path: Path) -> None:
    nested = tmp_path / "build"
    nested.mkdir()
    (nested / "generated.py").write_text("# line\n" * 600, encoding="utf-8")
    proc = _run_checker(tmp_path)
    assert proc.returncode == 0
    assert "Checked 0 files" in proc.stdout
    assert proc.stderr == ""


def test_line_count_errors_at_1000(tmp_path: Path) -> None:
    sample = tmp_path / "too_big.py"
    sample.write_text("# line\n" * 1000, encoding="utf-8")
    proc = _run_checker(sample)
    assert proc.returncode == 1
    assert "ERROR:" in proc.stderr
    assert "1000" in proc.stderr
