"""Run the BINGO update on this machine and push the result to `bingo-data`.

    python scripts/bingo/sync_local.py [--include-today] [--no-push] [--data-dir DIR]

The GitHub Actions runners are blocked by the Taiwan Lottery API (HTTP 403),
so the crawl runs locally instead (run by hand whenever the project is opened).

Each run:
  1. keeps a dedicated `git worktree` of `bingo-data` (default: <repo>/.bingo-data)
     and resets it to origin/bingo-data (the data is derived, so local state
     is disposable);
  2. fetches day by day, oldest first, from the newest stored day up to the last complete day
     (yesterday; --include-today adds today), so a machine that was off for days catches up in one run;
  3. runs update_bingo.py --day D for each day and makes one commit per day
     that brought new draws;
  4. pushes the commits to `bingo-data` (also the ones made before a failure).

Exit code is non-zero on any failure (API, git, lock held).
"""

import argparse
import json
import os
import subprocess
import sys
import time
from datetime import date, datetime, timedelta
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


def days_to_fetch(newest: date | None, today: date, include_today: bool) -> list[date]:
    """Oldest first, from the newest stored day up to the last complete day (or today).

    The newest stored day is re-fetched in case it was partial; once complete it
    brings nothing new and makes no commit.
    """
    end = today if include_today else today - timedelta(days=1)
    start = min(newest, end) if newest else end
    return [start + timedelta(days=i) for i in range((end - start).days + 1)]


def run_update(data_dir: Path, day: date) -> None:
    env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
    env.pop("GITHUB_OUTPUT", None)
    result = subprocess.run(
        [sys.executable, str(SCRIPT_DIR / "update_bingo.py"), "--data-dir", str(data_dir), "--day", day.isoformat()],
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


def commit_day(data_dir: Path, day: date) -> bool:
    """Fetch one day and commit it; False if that day brought nothing new."""
    run_update(data_dir, day)
    git(data_dir, "add", "data/bingo")
    if git(data_dir, "diff", "--cached", "--quiet", check=False).returncode == 0:
        return False
    draw_no = latest_draw_no(data_dir)
    git(data_dir, "commit", "-m", f"data(bingo): update {day.isoformat()} (draw {draw_no})")
    log(f"committed {day}: latest draw {draw_no}")
    return True


def sync(data_dir: Path, push: bool, include_today: bool) -> None:
    prepare_worktree(data_dir)

    newest = newest_stored_day(data_dir)
    days = days_to_fetch(newest, today_taipei(), include_today)
    log(f"newest stored day: {newest}; fetching {days[0]} .. {days[-1]} ({len(days)} days, one commit per day)")
    if newest is None:
        log("warning: no stored history found")

    commits = 0
    failure: SyncError | None = None
    for day in days:
        try:
            commits += commit_day(data_dir, day)
        except SyncError as exc:
            failure = exc  # keep and push the days that already succeeded
            break

    if commits and push:
        git(data_dir, "push", REMOTE, f"HEAD:{BRANCH}")
        log(f"pushed {commits} commit(s) to {REMOTE}/{BRANCH}")
    elif commits:
        log(f"--no-push: {commits} commit(s) kept locally, not pushed")
    else:
        log("nothing to commit")

    if failure is not None:
        raise failure


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--data-dir", type=Path, default=REPO_ROOT / ".bingo-data", help="worktree for the bingo-data branch")
    parser.add_argument("--include-today", action="store_true", help="also fetch today's draws so far (default: only complete days, up to yesterday)")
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
        sync(data_dir, push=not args.no_push, include_today=args.include_today)
    except SyncError as exc:
        log(f"ERROR: {exc}")
        return 1
    finally:
        lock_path.unlink(missing_ok=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
