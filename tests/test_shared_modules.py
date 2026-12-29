"""The modules shared by the kit and site-verify stay identical, and the check notices drift."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from scripts import sync_shared_modules as sync


def test_repository_copies_match():
    assert sync.drifted(sync.ROOT) == []


def test_check_fails_on_drift_and_sync_repairs_it(tmp_path, capsys):
    for folder in (sync.SOURCE, sync.MIRROR):
        (tmp_path / folder).mkdir(parents=True)
    for name in sync.MODULES:
        (tmp_path / sync.SOURCE / name).write_bytes(b"A = 1\n")
        (tmp_path / sync.MIRROR / name).write_bytes(b"A = 1\r\n")
    assert sync.main(["--check"], tmp_path) == 0
    (tmp_path / sync.MIRROR / "crawlers.py").write_bytes(b"A = 2\n")
    assert sync.main(["--check"], tmp_path) == 1
    assert "crawlers.py differs" in capsys.readouterr().out
    assert sync.main([], tmp_path) == 0
    assert (tmp_path / sync.MIRROR / "crawlers.py").read_bytes() == b"A = 1\n"
    (tmp_path / sync.MIRROR / "crawlers.py").unlink()
    assert sync.main(["--check"], tmp_path) == 1


def test_unknown_argument_is_refused(tmp_path):
    assert sync.main(["--force"], tmp_path) == 2
