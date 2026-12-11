import os
from functools import wraps
from pathlib import Path

HERMES_HOME = Path(os.path.expanduser(os.path.expandvars(
    os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
)))


class ProfileMismatchError(RuntimeError):
    """The active Hermes profile cannot safely use cached Dreaming paths."""


def require_active_profile() -> None:
    """Reject context-local switches before accessing any profile data."""
    try:
        from hermes_constants import get_hermes_home
    except ModuleNotFoundError as exc:
        if exc.name != "hermes_constants":
            raise ProfileMismatchError("Dreaming profile resolution failed") from exc
        get_hermes_home = lambda: os.path.expanduser(os.path.expandvars(
            os.environ.get("HERMES_HOME") or str(Path.home() / ".hermes")
        ))
    except Exception as exc:
        raise ProfileMismatchError("Dreaming profile resolution failed") from exc
    try:
        active = Path(get_hermes_home()).expanduser().resolve()
        captured = HERMES_HOME.expanduser().resolve()
    except Exception as exc:
        raise ProfileMismatchError("Dreaming profile resolution failed") from exc
    if active != captured:
        raise ProfileMismatchError(
            "Dreaming does not support switching Hermes profiles in this process; "
            "start a separate process with the desired HERMES_HOME."
        )


def guarded_entrypoint(func):
    @wraps(func)
    def wrapped(*args, **kwargs):
        require_active_profile()
        return func(*args, **kwargs)
    return wrapped

# Hermes built-in memory files
HERMES_MEMORIES_DIR = HERMES_HOME / "memories"
MEMORY_MD = HERMES_MEMORIES_DIR / "MEMORY.md"
USER_MD = HERMES_MEMORIES_DIR / "USER.md"

MEMORY_MD_LIMIT = 2200  # characters
USER_MD_LIMIT = 1375    # characters

# Dreaming state directory
DREAMING_DIR = HERMES_HOME / "dreaming"

DREAMS_MD = DREAMING_DIR / "DREAMS.md"
STATE_JSON = DREAMING_DIR / "state.json"
CANDIDATES_JSONL = DREAMING_DIR / "candidates.jsonl"
DECISIONS_JSONL = DREAMING_DIR / "decisions.jsonl"
PROMOTIONS_JSONL = DREAMING_DIR / "promotions.jsonl"
RUNS_DIR = DREAMING_DIR / "runs"
BACKUPS_DIR = DREAMING_DIR / "backups"
CONFIG_FILE = DREAMING_DIR / "config.yaml"


def ensure_dirs() -> None:
    for d in (DREAMING_DIR, RUNS_DIR, BACKUPS_DIR):
        d.mkdir(parents=True, exist_ok=True)
