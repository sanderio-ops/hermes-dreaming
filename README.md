# Hermes Dreaming — experimental fork

> **NOT SAFE FOR LIVE USE.** Do not deploy, schedule, or use this fork with real
> profiles or memories. It is for isolated experiments with synthetic data only.
> Profile context propagation is not fully solved, and concurrent runs and memory
> writes remain unsafe. Upstream issues [#16](https://github.com/alejandroiglesias/hermes-dreaming/issues/16)
> and [#17](https://github.com/alejandroiglesias/hermes-dreaming/issues/17) remain unresolved here.

## Fork artifact

This fork omits the non-runtime `site/` directory and its GitHub Pages deployment workflow. The site contained documentation that triggered Hermes' plugin installation scanner; it was removed rather than altered to evade the scan. The upstream project and its documentation remain available at [alejandroiglesias/hermes-dreaming](https://github.com/alejandroiglesias/hermes-dreaming). The original MIT copyright and license are preserved in [LICENSE](LICENSE).

A background memory consolidation plugin for [Hermes](https://hermes-agent.nousresearch.com), built around Hermes' small, always-prompt-visible memory model.

## What it does

Hermes durable memory (`MEMORY.md` ≈2,200 chars, `USER.md` ≈1,375 chars) is scarce and injected into every session prompt. Hermes Dreaming runs a periodic three-phase consolidation cycle:

- **Light** — scans recent sessions for candidate facts/preferences
- **Deep** — identifies patterns, contradictions, supersessions
- **REM** — scores candidates and applies at most a few high-confidence memory operations (`add`, `replace`, `remove`)

A successful run may produce **zero durable writes**. The goal is highest future usefulness per character, not more memories.

> Note: memory mutations take effect on the **next** session start (Hermes loads memory as a frozen snapshot at session init).

**Profile limitation:** Dreaming captures its home at import time. Set `HERMES_HOME` before starting Hermes to use a profile. Context-local switches to another home in the same process are not supported: commands, tools and the session hook fail closed instead of accessing either profile. Use a separate process for each home. This guard covers plugin entry points, not direct calls to internal storage helpers.

**Memory format:** Both files use Hermes' exact `\n§\n` entry delimiter. A
multiline block without that delimiter is one entry, even when it looks like
multiple legacy Dreaming bullets. Dreaming cannot infer the original intent and
never automatically splits or migrates it. Replace/remove require one complete,
unique entry including any bullet prefix; partial or duplicate matches are
refused. Adds preserve existing text and create a separated entry. Embedded
delimiter sequences and carriage returns in mutation input are refused; files
containing carriage returns require manual review. Literal `§` elsewhere is
ordinary text. These format safeguards do not solve the concurrency and crash
consistency blockers below.

Memory files are read as UTF-8 with an optional leading BOM, which is excluded from entry matching and character counts. Dreaming writes UTF-8, preserving an existing leading BOM; files without one remain BOM-free. Other text, including interior U+FEFF characters, is not removed by BOM handling. Mutations that would place a content U+FEFF at the start of the decoded file are refused for manual review, even when the file already has a BOM.

**Ownership and concurrency limitations:** Agent tools require an explicitly started
run owned by the caller's session; absent or ownerless runs are rejected. Integration
paths that do not supply a session ID cannot complete a cycle. Run replacement and
sidecar/report writes are not transactionally isolated from every concurrent tool
call; crash recovery is not atomic across state, memory, and audit files. Live
mutations share the target `.md.lock` with cooperating Hermes MemoryStore writers,
using POSIX flock; Dreaming waits up to five seconds for a target lock, then
returns an error without a memory mutation. It requires O_NOFOLLOW, a regular
lock file owned by the effective user, and an unchanged inode at acquisition.
This check cannot prevent replacement after acquisition; lock files must never be
deleted or replaced while writers run.
This does **not** protect against writers that ignore that lock. In particular,
the Hermes dashboard reset can delete memory during a Dreaming write and Dreaming
can silently restore the deleted content. Manual edits and other uncooperative
writers have the same class of risk. Backups of the other target are not locked.
These remain blockers: **do not run live**, even if MemoryStore cooperates.

Startup writes `state.json.start-uncertain` before creating pending state. A marker
entry of any type, including a dangling symlink, blocks new starts, tool
authorization and finalization; lookup errors other than absence propagate. If an
error occurs after marker rename but before its directory fsync succeeds, the
entry can be visible even though its durability is unknown. While the entry is
visible, preserve it, state, run record, diary and logs for operator inspection;
do not automatically remove it or retry. A missing or unknown run status likewise
requires manual investigation. Recovery requires confirming no run is active and
reconciling all affected files.

The marker is unlinked only after writing running state; unlink failure leaves a
visible marker and blocks the run. After unlink succeeds, however, a process can
fail before start returns or the prompt is delivered, leaving a running state with
no marker. Marker removal is not fsynced, so a crash may instead restore it and
cause a false alarm. The guard relies on filesystem and storage fsync behavior;
failed fsyncs, power loss, storage failure or unsynced newly created parents can
make durability unknowable. It does not guarantee safety across arbitrary crashes
or faulty storage. Startup, diary, memory and audit writes are not one transaction.

## Experimental installation example

For an isolated test only, use the public `sanderio-ops/hermes-dreaming` fork
and the exact 40-character commit SHA from its `experimental/profile-safety`
branch below. This is not a recommendation to deploy. Keep the installation
scanner enabled; do not override or bypass its verdict.

```bash
# In an isolated environment with a disposable HERMES_HOME and synthetic data:
hermes plugins install sanderio-ops/hermes-dreaming --ref <EXPERIMENTAL_BRANCH_COMMIT_SHA> --no-enable
```

The SHA must identify the reviewed commit on `experimental/profile-safety`.
Installing the upstream repository would not install this fork.

## Commands

Cron installation is hard-disabled in this fork, regardless of schedule. This
does not disable or remove existing jobs: they may still execute and must be
inspected and managed separately. The `run` and `compact` commands and direct
tools remain capable of live mutation and are unsafe; use disposable profiles
and synthetic data only. Review mode can still write Dreaming state and reports.

```
/dreaming run       — live cycle (unsafe; isolated synthetic data only)
/dreaming review    — dry-run; proposes ops without mutating memory
/dreaming status    — last run, candidate counts, memory usage
/dreaming compact   — merge duplicates + remove obsolete; no new adds
```

CLI equivalents:

```bash
hermes dreaming run
hermes dreaming review
hermes dreaming status
hermes dreaming compact
hermes dreaming install-cron   # disabled; does not change existing jobs
```

## State files

Dreaming state lives in `$HERMES_HOME/dreaming/`, or `~/.hermes/dreaming/` when
`HERMES_HOME` is unset:

```
~/.hermes/dreaming/
├── DREAMS.md           # human-readable audit diary
├── state.json          # last run metadata
├── candidates.jsonl    # staged Light-phase candidates
├── decisions.jsonl     # all Deep/REM decisions (including rejections)
├── promotions.jsonl    # applied memory operations (includes sidecar metadata)
├── runs/               # per-run JSON records
└── backups/            # timestamped MEMORY.md / USER.md snapshots
```

## Configuration

```yaml
dreaming:
  enabled: true
  schedule: '0 3 * * *'
  max_changes_per_run: 3
```

## Isolated tests

The full suite includes CLI and gateway dispatch tests that start the real Hermes
agent loop in separate processes with disposable homes and a local scripted
provider. They require a Hermes checkout with `.venv/bin/python`; set
`HERMES_ROOT` if it is not `/opt/hermes`. The subprocess uses Hermes' Python,
not the test runner's Python, so installing Dreaming dependencies only in the
runner venv does not make them available to it. Do not install them into a live
Hermes environment. For example, using a scratch directory and a test venv with
the same Python version and platform as Hermes:

```bash
SCRATCH=$(mktemp -d)
python3 -m venv "$SCRATCH/venv"
"$SCRATCH/venv/bin/python" -m pip install -e '.[dev]'
"$SCRATCH/venv/bin/python" -m pip install --target "$SCRATCH/deps" 'filelock>=3.13' 'PyYAML>=6.0'
mkdir -p "$SCRATCH/home"
HOME="$SCRATCH/home" HERMES_HOME="$SCRATCH/home/profile" \
  DREAMING_TEST_DEPS="$SCRATCH/deps" \
  "$SCRATCH/venv/bin/python" -m pytest tests
```

`DREAMING_TEST_DEPS` is added only to the isolated subprocess import path. Missing
dependencies and subprocess errors fail the tests; they are not skipped. The
cron-installation tests also import Hermes' `cron` module: add the Hermes source
tree and its compatible site-packages directory to `PYTHONPATH`, as described
below, when running those tests. The
surface harness captures CLI/gateway injection, then explicitly passes the prompt
and session ID into the real agent loop; it is not a full interactive UI test.

To include the installed-Hermes memory format and writer-race tests, also set
`HERMES_SOURCE` to the Hermes source directory and add it to the runner's
`PYTHONPATH`. The runner and race subprocesses need Hermes' own dependencies as
well as Dreaming's. For a compatible Python version, one option is to append the
existing Hermes virtualenv's site-packages directory to both `PYTHONPATH` and
`DREAMING_TEST_DEPS` (read-only; do not install into that virtualenv). The
race suite intentionally skips the USER reset case; it characterizes the
uncooperative dashboard reset against MEMORY instead.

## Design

See [docs/implementation-brief.md](docs/implementation-brief.md) for the full design brief.
