"""Run the BINGO update on this machine and push the result to `bingo-data`.

    python scripts/bingo/sync_local.py [--no-push] [--data-dir DIR]

The GitHub Actions runners are blocked by the Taiwan Lottery API (HTTP 403),
so the crawl runs locally instead (e.g. from Windows Task Scheduler).

Each run:
  1. keeps a dedicated `git worktree` of `bingo-data` (default: <repo>/.bingo-data)
     and resets it to origin/bingo-data (the data is derived, so local state
     is disposable);
  2. works out how far back to fetch from the newest stored day, so a
     machine that was off for days catches up in one run;
  3. runs update_bingo.py;
  4. commits and pushes to `bingo-data` only if there is something new.

Exit code is non-zero on any failure (API, git, lock held).
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[1]
sys.path.insert(0, str(SCRIPT_DIR))

from fetch_bingo import TAIPEI, today_taipei  # noqa: E402

BRANCH = "bingo-data"
REMOTE = "origin"
STALE_LOCK_SECONDS = 60 * 60
MAX_LOG_BYTES = 512 * 1024

LOG_PATH = REPO_ROOT / ".bingo-sync.log"


def log(message: str) -> None:
    line = f"[{datetime.now(TAIPEI).isoformat(timespec='seconds')}] {message}"
    if sys.stdout is not None:  # pythonw.exe has no stdout
        try:
            print(line, flush=True)
        except OSError:
            pass
    try:
        if LOG_PATH.exists() and LOG_PATH.stat().st_size > MAX_LOG_BYTES:
            LOG_PATH.replace(LOG_PATH.with_name(LOG_PATH.name + ".1"))
        with LOG_PATH.open("a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except OSError:
        pass


class SyncError(RuntimeError):
    pass


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    if check and result.returncode != 0:
        raise SyncError(f"git {' '.join(args)} failed ({result.returncode}): {(result.stderr or result.stdout).strip()}")
    return result


def acquire_lock(path: Path) -> None:
    """Exclusive lock file so two overlapping runs cannot touch the worktree together."""
    if path.exists() and time.time() - path.stat().st_mtime > STALE_LOCK_SECONDS:
        log(f"removing stale lock {path}")
        path.unlink()
    try:
        fd = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    except FileExistsError:
        raise SyncError(f"another sync is running (lock file {path}); delete it if that is not true") from None
    with os.fdopen(fd, "w") as fh:
        fh.write(str(os.getpid()))


def prepare_worktree(data_dir: Path) -> None:
    """Make data_dir an up-to-date, clean checkout of origin/bingo-data."""
    git(REPO_ROOT, "fetch", "--prune", REMOTE, BRANCH)
    remote_ref = f"{REMOTE}/{BRANCH}"
    if not (data_dir / ".git").exists():
        log(f"creating worktree {data_dir}")
        git(REPO_ROOT, "worktree", "prune")
        git(REPO_ROOT, "worktree", "add", "--detach", str(data_dir), remote_ref)
    else:
        git(data_dir, "reset", "--hard", remote_ref)
        git(data_dir, "clean", "-fd", "data/bingo")


def newest_stored_day(data_dir: Path) -> date | None:
    days = []
    for path in (data_dir / "data" / "bingo" / "history").glob("*.json"):
        try:
            days.append(date.fromisoformat(path.stem))
        except ValueError:
            continue
    return max(days) if days else None


def backfill_days_needed(newest: date | None, today: date) -> int:
    """update_bingo.py fetches today + yesterday + N earlier days (offsets 0..N+1).

    Re-fetching the newest stored day itself completes it if it was partial.
    """
    if newest is None:
        return 0
    return max((today - newest).days - 1, 0)


def run_update(data_dir: Path, backfill: int) -> None:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("GITHUB_OUTPUT", None)
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "update_bingo.py"), "--data-dir", str(data_dir), "--backfill-days", str(backfill)],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        env=env,
    )
    for line in (result.stdout or "").splitlines():
        log(f"  {line}")
    if result.returncode != 0:
        for line in (result.stdout + result.stderr).splitlines():
            if "::error::" in line:
                raise SyncError(line.split("::error::", 1)[1])
        raise SyncError(f"update_bingo.py exited {result.returncode}: {(result.stderr or '').strip()[-500:]}")


def latest_draw_no(data_dir: Path) -> str:
    latest = json.loads((data_dir / "data" / "bingo" / "latest.json").read_text(encoding="utf-8"))
    return str(latest["draw_no"])


def sync(data_dir: Path, push: bool) -> None:
    prepare_worktree(data_dir)

    newest = newest_stored_day(data_dir)
    today = today_taipei()
    backfill = backfill_days_needed(newest, today)
    log(f"newest stored day: {newest}; today: {today}; backfill-days: {backfill}")
    if newest is None:
        log("warning: no stored history found; fetching today and yesterday only")

    run_update(data_dir, backfill)

    git(data_dir, "add", "data/bingo")
    if git(data_dir, "diff", "--cached", "--quiet", check=False).returncode == 0:
        log("nothing to commit")
        return

    draw_no = latest_draw_no(data_dir)
    git(data_dir, "commit", "-m", f"data(bingo): update draw {draw_no}")
    log(f"committed: update draw {draw_no}")

    if not push:
        log("--no-push: skipping push")
        return
    git(data_dir, "push", REMOTE, f"HEAD:{BRANCH}")
    log(f"pushed to {REMOTE}/{BRANCH}")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=REPO_ROOT / ".bingo-data", help="worktree for the bingo-data branch")
    parser.add_argument("--no-push", action="store_true", help="commit locally but do not push (for testing)")
    args = parser.parse_args()

    data_dir = args.data_dir.resolve()
    lock_path = data_dir.with_name(data_dir.name + ".lock")
    try:
        acquire_lock(lock_path)
    except SyncError as exc:
        log(f"ERROR: {exc}")
        return 1
    try:
        sync(data_dir, push=not args.no_push)
    except SyncError as exc:
        log(f"ERROR: {exc}")
        return 1
    finally:
        lock_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
