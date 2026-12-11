from pathlib import Path


def test_fork_omits_non_runtime_site():
    assert not (Path(__file__).resolve().parents[1] / "site").exists()
