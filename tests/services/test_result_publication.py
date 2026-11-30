#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""결과 파일 묶음의 커밋과 프로세스 중단 후 재생 검증."""

import os
import select
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from services.result_publication import commit_result_files, result_publication_lock


@pytest.mark.parametrize("after", [-1, 0, 1, 2])
def test_prepared_commit_replays_after_sigkill(tmp_path: Path, after: int) -> None:
    names = ("signals_log.csv", "vcp_signals_latest.json")
    for name in names:
        (tmp_path / name).write_text("old", encoding="utf-8")

    script = """
import os, signal, sys
from pathlib import Path
from services import result_publication as publication
data, after = sys.argv[1], int(sys.argv[2])
replace = publication.os.replace
installed = 0
def stop(source, dest):
    global installed
    if after == -1 and Path(dest).name == 'manifest.json':
        os.kill(os.getpid(), signal.SIGKILL)
    if Path(dest).parent == Path(data):
        if installed == after:
            os.kill(os.getpid(), signal.SIGKILL)
        installed += 1
    return replace(source, dest)
publication.os.replace = stop
if after == 2:
    cleanup = publication._clear_staging
    def stop_before_cleanup(staging):
        if installed == after:
            os.kill(os.getpid(), signal.SIGKILL)
        return cleanup(staging)
    publication._clear_staging = stop_before_cleanup
publication.commit_result_files(data, {"signals_log.csv":"new csv", "vcp_signals_latest.json":"new latest"})
"""
    root = Path(__file__).resolve().parents[2]
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path), str(after)], cwd=root, check=False, timeout=15,
    )
    assert result.returncode == -signal.SIGKILL

    with result_publication_lock(tmp_path):
        assert (tmp_path / names[0]).read_text(encoding="utf-8") == ("old" if after == -1 else "new csv")
        assert (tmp_path / names[1]).read_text(encoding="utf-8") == ("old" if after == -1 else "new latest")
    with result_publication_lock(tmp_path):
        assert not (tmp_path / ".result-publication.pending").exists()


def test_validation_does_not_publish_partial_commit(tmp_path: Path) -> None:
    result_file = tmp_path / "signals_log.csv"
    result_file.write_text("old", encoding="utf-8")
    with pytest.raises(ValueError):
        commit_result_files(tmp_path, {"signals_log.csv": "new", "../kr_ai_analysis.json": "unsafe"})
    assert result_file.read_text(encoding="utf-8") == "old"


def test_staging_error_keeps_previous_group(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from services import result_publication as publication

    result_file = tmp_path / "signals_log.csv"
    result_file.write_text("old", encoding="utf-8")
    original = publication._write_durable

    def fill_disk(path: Path, data: bytes) -> None:
        if path.name == "1":
            raise OSError("disk full")
        original(path, data)

    monkeypatch.setattr(publication, "_write_durable", fill_disk)
    with pytest.raises(OSError, match="disk full"):
        commit_result_files(tmp_path, {"signals_log.csv": "new", "vcp_signals_latest.json": "new"})
    with result_publication_lock(tmp_path):
        assert result_file.read_text(encoding="utf-8") == "old"
        assert not (tmp_path / "vcp_signals_latest.json").exists()


def test_reader_waits_until_all_files_are_installed(tmp_path: Path) -> None:
    writer_code = """
import sys
from pathlib import Path
from services import result_publication as publication
data = Path(sys.argv[1])
replace = publication.os.replace
def pause(source, dest):
    replace(source, dest)
    if Path(dest) == data / 'signals_log.csv':
        print('first file installed', flush=True)
        sys.stdin.readline()
publication.os.replace = pause
publication.commit_result_files(data, {'signals_log.csv':'new csv','vcp_signals_latest.json':'new latest'})
"""
    reader_code = """
import sys
from pathlib import Path
from services.result_publication import result_publication_lock
data = Path(sys.argv[1])
print('reading', flush=True)
with result_publication_lock(data):
    print((data/'signals_log.csv').read_text(), (data/'vcp_signals_latest.json').read_text(), flush=True)
"""
    root = Path(__file__).resolve().parents[2]
    children = []
    try:
        for code in (writer_code, reader_code):
            children.append(subprocess.Popen(
                [sys.executable, "-c", code, str(tmp_path)], cwd=root,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
            ))
            assert select.select([children[-1].stdout], [], [], 10)[0]
            expected = "first file installed" if code == writer_code else "reading"
            assert children[-1].stdout.readline().strip() == expected
        writer, reader = children
        assert not select.select([reader.stdout], [], [], 0.2)[0]
        writer.communicate("\n", timeout=10)
        output, _ = reader.communicate(timeout=10)
        assert output.strip() == "new csv new latest"
        assert writer.returncode == reader.returncode == 0
    finally:
        for child in children:
            if child.poll() is None:
                child.kill()
                child.communicate(timeout=10)
