"""Opt-in integration against a real Hermes checkout; all data is synthetic.

Run with HERMES_SOURCE=/path/to/hermes python -m pytest tests/test_installed_hermes_races.py.
These are regression *characterization* tests: the observed lost writes are bugs,
not desired behavior. No production code is patched; only the write boundary is
instrumented to force the interleaving.
"""
import os
from pathlib import Path
import subprocess
import sys

import pytest


@pytest.mark.parametrize("other", ["memory_store", "dashboard_reset", "lock_interop"])
def test_installed_hermes_uncoordinated_writers(tmp_path, other):
    source = os.environ.get("HERMES_SOURCE")
    if not source or not (Path(source) / "tools/memory_tool_store.py").is_file():
        pytest.skip("set HERMES_SOURCE to an installed Hermes source tree")
    assert source is not None
    home = tmp_path / "home"
    home.mkdir()
    env = {"HOME": str(home), "HERMES_HOME": str(home), "PATH": os.defpath,
           "PYTHONPATH": os.pathsep.join([str(Path(__file__).resolve().parents[1]),
                                        source, os.environ.get("DREAMING_TEST_DEPS", "")])}
    result = subprocess.run([sys.executable, __file__, other], env=env, text=True,
                            capture_output=True, timeout=30)
    assert result.returncode == 0, result.stdout + result.stderr


def _exercise(other):
    import asyncio
    import json
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from hermes_dreaming import memory_io, paths
    from hermes_dreaming.tools import apply_memory_op
    from tools.memory_tool_store import MemoryStore

    home = Path(os.environ["HERMES_HOME"])
    assert paths.HERMES_HOME == home
    mem = home / "memories" / "MEMORY.md"
    mem.parent.mkdir()
    mem.write_text("- Original.\n", encoding="utf-8")
    paths.DREAMING_DIR.mkdir()
    run_id = "2099-01-01T03:00:00+00:00"
    paths.STATE_JSON.write_text(json.dumps({"current_run": {
        "started_at": run_id, "status": "running", "dry_run": False,
        "owner_session_id": "synthetic-owner", "backup_created": False,
    }}), encoding="utf-8")
    params = {"run_id": run_id, "op": "add", "target": "memory",
              "new_text": "- Dreaming entry.", "reason": "Synthetic test.",
              "sources": ["synthetic-session"], "score": 0.99}

    if other == "lock_interop":
        from filelock import FileLock, Timeout
        lock_path = mem.with_suffix(".md.lock")
        # Real Hermes flock and filelock contend on the identical inode.
        with MemoryStore._file_lock(mem):
            with pytest.raises(Timeout):
                FileLock(str(lock_path), timeout=0).acquire()
            # Dreaming nevertheless completes while that lock is held: it uses
            # its state lock, not the shared MEMORY.md.lock.
            with ThreadPoolExecutor(max_workers=1) as pool:
                result = pool.submit(apply_memory_op.handler, params,
                                     session_id="synthetic-owner").result(timeout=10)
                assert result["applied"], result
        with FileLock(str(lock_path), timeout=0):
            pass
        return

    ready, proceed = threading.Event(), threading.Event()
    original_write = memory_io._write_atomic

    def pause_after_read(path, content):
        assert path == mem
        ready.set()
        assert proceed.wait(10), "test did not release Dreaming"
        return original_write(path, content)

    memory_io._write_atomic = pause_after_read
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            future = pool.submit(apply_memory_op.handler, params, session_id="synthetic-owner")
            try:
                assert ready.wait(10), "Dreaming never reached its write boundary"
                if other == "memory_store":
                    result = MemoryStore().add("memory", "Hermes entry.")
                    assert result["success"], result
                    assert "Hermes entry." in mem.read_text(encoding="utf-8")
                else:
                    from hermes_cli.web_models import MemoryReset
                    from hermes_cli.web_routers.ops import reset_memory
                    result = asyncio.run(reset_memory(MemoryReset(target="memory")))
                    assert result == {"ok": True, "deleted": ["MEMORY.md"]}, result
                    assert not mem.exists()
            finally:
                proceed.set()
            result = future.result(timeout=10)
            assert result["applied"], result
    finally:
        memory_io._write_atomic = original_write

    final = mem.read_text(encoding="utf-8")
    assert "- Original." in final and "- Dreaming entry." in final
    if other == "memory_store":
        assert "Hermes entry." not in final  # successful concurrent write lost
    else:
        assert mem.exists()  # successful reset undone by stale Dreaming write


if __name__ == "__main__":
    _exercise(sys.argv[1])
