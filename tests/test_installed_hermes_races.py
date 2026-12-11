"""Opt-in real Hermes integration; all homes and memories are synthetic.

HERMES_SOURCE=/opt/hermes python -m pytest tests/test_installed_hermes_races.py
The reset characterization intentionally demonstrates an unresolved unsafe race.
"""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("scenario", ["hermes_waits", "dreaming_waits", "dashboard_reset", "hermes_timeout"])
@pytest.mark.parametrize("target", ["memory", "user"])
def test_installed_hermes_writers(tmp_path, scenario, target):
    if scenario == "dashboard_reset" and target == "user":
        pytest.skip("reset race is characterized on memory")
    source = os.environ.get("HERMES_SOURCE")
    if not source or not (Path(source) / "tools/memory_tool_store.py").is_file():
        pytest.skip("set HERMES_SOURCE to an installed Hermes source tree")
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "HERMES_HOME": str(home), "PATH": os.defpath,
           "PYTHONPATH": os.pathsep.join([str(Path(__file__).resolve().parents[1]), source,
                                         os.environ.get("DREAMING_TEST_DEPS", "")])}
    result = subprocess.run([sys.executable, __file__, scenario, target], env=env,
                            text=True, capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise(scenario, target):
    import asyncio
    import json
    import threading
    import hashlib
    from concurrent.futures import ThreadPoolExecutor
    from contextlib import contextmanager

    from hermes_dreaming import memory_io, paths
    from hermes_dreaming.tools import apply_memory_op
    from tools.memory_tool_store import MemoryStore

    home = Path(os.environ["HERMES_HOME"])
    assert paths.HERMES_HOME == home
    mem = home / "memories" / ("MEMORY.md" if target == "memory" else "USER.md")
    mem.parent.mkdir()
    mem.write_text("- Original.\n", encoding="utf-8")
    paths.DREAMING_DIR.mkdir()
    run_id = "2099-01-01T03:00:00+00:00"
    paths.STATE_JSON.write_text(json.dumps({"current_run": {
        "started_at": run_id, "status": "running", "dry_run": False,
        "owner_session_id": "synthetic-owner", "backup_created": False,
    }}), encoding="utf-8")
    params = {"run_id": run_id, "op": "add", "target": target,
              "target_hash": hashlib.sha256(mem.read_bytes()).hexdigest(),
              "target_exists": True,
              "new_text": "- Dreaming entry.", "reason": "Synthetic test.",
              "sources": ["synthetic-session"], "score": 0.99}
    # Pre-create the real lock inode, as an earlier Hermes write would.
    with MemoryStore._file_lock(mem):
        pass
    ready, proceed, started = threading.Event(), threading.Event(), threading.Event()
    original_dreaming = memory_io._write_atomic
    original_hermes = MemoryStore._write_file
    original_hermes_lock = MemoryStore._file_lock
    original_dream_lock = apply_memory_op.hermes_target_lock

    @contextmanager
    def observed_hermes_lock(path):
        started.set()
        with original_hermes_lock(path):
            yield

    @contextmanager
    def observed_dream_lock(path):
        started.set()
        with original_dream_lock(path):
            yield

    MemoryStore._file_lock = staticmethod(observed_hermes_lock)
    apply_memory_op.hermes_target_lock = observed_dream_lock

    def pause_dreaming(path, content):
        ready.set()
        assert proceed.wait(10)
        return original_dreaming(path, content)

    def pause_hermes(path, entries):
        ready.set()
        assert proceed.wait(10)
        return original_hermes(path, entries)

    def dreaming():
        return apply_memory_op.handler(params, session_id="synthetic-owner")

    def hermes():
        return MemoryStore().add(target, "Hermes entry.")

    if scenario == 'hermes_timeout':
        from functools import partial
        apply_memory_op.hermes_target_lock = partial(original_dream_lock, timeout=0.1)
        state_before = paths.STATE_JSON.read_bytes()
        original_text = mem.read_bytes()
        with original_hermes_lock(mem):
            inode = mem.with_suffix('.md.lock').stat().st_ino
            result = dreaming()
            assert not result['applied'] and 'timed out' in result['error'].lower(), result
            assert mem.read_bytes() == original_text
            assert paths.STATE_JSON.read_bytes() == state_before
            assert mem.with_suffix('.md.lock').stat().st_ino == inode
        with original_hermes_lock(mem):
            pass
        from hermes_dreaming.state import locked_state
        with locked_state():
            pass
        return

    if scenario in ("hermes_waits", "dashboard_reset"):
        memory_io._write_atomic = pause_dreaming
        first, second = dreaming, hermes
    else:
        MemoryStore._write_file = staticmethod(pause_hermes)
        first, second = hermes, dreaming
    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(first)
        try:
            assert ready.wait(10), "first writer did not reach write boundary"
            inode = mem.with_suffix(".md.lock").stat().st_ino if scenario != "dashboard_reset" else None
            started.clear()
            if scenario == "dashboard_reset":
                from hermes_cli.web_models import MemoryReset
                from hermes_cli.web_routers.ops import reset_memory
                result = asyncio.run(reset_memory(MemoryReset(target="memory")))
                assert result == {"ok": True, "deleted": ["MEMORY.md"]}, result
                assert not mem.exists()
                f2 = None
            else:
                f2 = pool.submit(second)
                assert started.wait(10)
                assert not f2.done(), "second writer did not wait for the first"
                # Give a non-cooperating writer a chance to finish.
                threading.Event().wait(0.5)
                assert not f2.done(), "second writer bypassed target lock"
        finally:
            proceed.set()
        result1 = f1.result(timeout=10)
        assert result1.get("applied") or result1.get("success"), result1
        if f2:
            result2 = f2.result(timeout=10)
            if scenario == "dreaming_waits":
                assert result2.get("conflict") is True, result2
                assert "Hermes entry." in mem.read_text(encoding="utf-8")
                assert "Dreaming entry." not in mem.read_text(encoding="utf-8")
            else:
                assert result2.get("applied") or result2.get("success"), result2
                assert mem.with_suffix(".md.lock").stat().st_ino == inode
    final = mem.read_text(encoding="utf-8")
    assert "- Original." in final
    if scenario != "dreaming_waits":
        assert "- Dreaming entry." in final
    if scenario == "dashboard_reset":
        assert mem.exists()  # negative regression: reset was silently undone
    else:
        assert "Hermes entry." in final


if __name__ == "__main__":
    _exercise(sys.argv[1], sys.argv[2])
