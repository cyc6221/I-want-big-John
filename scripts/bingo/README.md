# scripts/bingo

BINGO BINGO draw-data crawler. It is **not** part of `scripts/run.py`: it does not read `raw-data/` or write into `docs/`. It runs **locally** via `sync_local.py` (Windows Task Scheduler) and writes to the `bingo-data` branch. The GitHub Actions workflow `.github/workflows/update-bingo.yml` is kept for manual runs only: since 2026-12-02 the Taiwan Lottery API answers GitHub runner IPs with HTTP 403, while the same request from a home connection works.

| File | Role |
| --- | --- |
| `fetch_bingo.py` | Calls the official API (`api.taiwanlottery.com/TLCAPIWeB/Lottery/BingoResult`), validates and normalises draws. Any network/shape problem raises `BingoFetchError`. |
| `bingo_statistics.py` | Builds `stats.json` from the full history (named to avoid shadowing the stdlib `statistics`). |
| `update_bingo.py` | CLI: fetch today + yesterday (+ `--backfill-days N`, or only `--day YYYY-MM-DD`), keep only unseen `draw_no`s, rewrite JSON only if something is new. |
| `sync_local.py` | Local driver: keeps a `bingo-data` worktree, runs `update_bingo.py --day D` for each day since the newest stored one, one commit per day, then pushes. |

## Data layout (on the `bingo-data` branch)

```
data/bingo/latest.json              newest draw
data/bingo/history.json             newest 1000 draws (rolling window, newest first)
data/bingo/history/YYYY-MM-DD.json  full archive, one file per day, oldest first
data/bingo/stats.json               descriptive stats over the whole archive
```

Draw object: `draw_no`, `draw_time`, `draw_time_derived`, `numbers` (20, sorted), `draw_order` (20, as drawn), `super_number`, `big_small` (大/小/和), `odd_even` (單/雙/和).

- The API returns no draw time. `draw_time` is derived from the schedule (07:05, then every 5 minutes, 203 draws a day, Asia/Taipei), hence `draw_time_derived: true`.
- 大 = at least 13 of the 20 numbers are 41–80; 小 = at least 13 are 1–40; 單/雙 likewise by parity; otherwise 和. The official value from the API is stored; a mismatch with this rule only prints a warning.
- The API only has roughly the last three years of draws.
- Stats describe past results only; they are not predictions.

## Create the `bingo-data` branch (once)

```bash
git switch --orphan bingo-data
git commit --allow-empty -m "chore: init bingo-data branch"
git push -u origin bingo-data
git switch main
```

The branch has no shared history with `main` and is never merged into it. Only the local sync (and the manual workflow) pushes to it; the `main` ruleset does not apply (it targets `refs/heads/main` only).

## Automatic local sync

```powershell
python scripts/bingo/sync_local.py            # fetch everything since the last stored day, commit, push
python scripts/bingo/sync_local.py --no-push  # same, but only commit locally (testing)
```

- First run creates a git worktree at `<repo>/.bingo-data` (git-ignored) and resets it to `origin/bingo-data` on every run; that data is derived, so nothing local is precious.
- It fetches one day at a time, oldest first, starting from the newest `history/YYYY-MM-DD.json` (or yesterday, if later), and makes **one commit per day** (`data(bingo): update 2026-12-02 (draw N)`). A machine that was off for days catches up in one run (the API keeps about three years). If a day fails midway, the earlier days are still pushed and the run exits non-zero.
- While the current day is still in progress, every run that sees new draws adds another commit for that day.
- A lock file (`.bingo-data.lock`) stops overlapping runs; a lock older than 1 hour is treated as stale.
- Output is appended to `<repo>/.bingo-sync.log` (rotated at 512 KB). Exit code is non-zero on failure.
- Pushing uses your normal git credentials (Git Credential Manager).

Run it every 10 minutes from Task Scheduler (`StartWhenAvailable` runs a missed run after wake-up; `pythonw.exe` avoids a console window). Adjust the paths:

```powershell
$repo = "C:\Users\LENOVO\Desktop\I-want-big-John"
$python = (Get-Command pythonw.exe).Source
$action = New-ScheduledTaskAction -Execute $python -Argument "scripts\bingo\sync_local.py" -WorkingDirectory $repo
$trigger = New-ScheduledTaskTrigger -Once -At (Get-Date) -RepetitionInterval (New-TimeSpan -Minutes 10)
$settings = New-ScheduledTaskSettingsSet -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit (New-TimeSpan -Minutes 15)
Register-ScheduledTask -TaskName "IWBJ bingo sync" -Action $action -Trigger $trigger -Settings $settings
```

Remove it with `Unregister-ScheduledTask -TaskName "IWBJ bingo sync" -Confirm:$false`.

## Run manually without touching the branch

```bash
mkdir /tmp/bingo-data && git -C /tmp/bingo-data init
python scripts/bingo/update_bingo.py --data-dir /tmp/bingo-data --backfill-days 1
python scripts/bingo/update_bingo.py --data-dir /tmp/bingo-data --backfill-days 1   # prints "no new draws; nothing written"
```

Exit code is non-zero (and nothing is written) if the API fails or returns malformed data.
