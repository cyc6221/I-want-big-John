# scripts/bingo

BINGO BINGO draw-data crawler. It is **not** part of `scripts/run.py`: it does not read `raw-data/` or write into `docs/`. It runs **locally** via `sync_local.py` (run by hand) and writes to the `bingo-data` branch. The GitHub Actions workflow `.github/workflows/update-bingo.yml` is kept for manual runs only: since 2026-12-02 the Taiwan Lottery API answers GitHub runner IPs with HTTP 403, while the same request from a home connection works.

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

## Local sync

Run it by hand whenever you open the project; it catches up on everything missed since the last run.

```powershell
python scripts/bingo/sync_local.py                  # complete days up to yesterday, one commit per day, then push
python scripts/bingo/sync_local.py --include-today  # also today's draws so far (one more commit for today each time)
python scripts/bingo/sync_local.py --no-push        # commit locally only (testing)
```

- First run creates a git worktree at `<repo>/.bingo-data` (git-ignored) and resets it to `origin/bingo-data` on every run; that data is derived, so nothing local is precious.
- It fetches one day at a time, oldest first, starting from the newest `history/YYYY-MM-DD.json`, and makes **one commit per day** (`data(bingo): update 2026-12-02 (draw N)`). By default it stops at yesterday so every day is committed once, complete. The API keeps about three years. If a day fails midway, the earlier days are still pushed and the run exits non-zero.
- A lock file (`.bingo-data.lock`) stops overlapping runs; a lock older than 1 hour is treated as stale.
- Output is appended to `<repo>/.bingo-sync.log` (rotated at 512 KB). Pushing uses your normal git credentials.

`latest.json` therefore lags by up to a day; that is intended. To get near-real-time data again, run it from Task Scheduler with `--include-today` every 10 minutes.

## Run manually without touching the branch

```bash
mkdir /tmp/bingo-data && git -C /tmp/bingo-data init
python scripts/bingo/update_bingo.py --data-dir /tmp/bingo-data --backfill-days 1
python scripts/bingo/update_bingo.py --data-dir /tmp/bingo-data --backfill-days 1   # prints "no new draws; nothing written"
```

Exit code is non-zero (and nothing is written) if the API fails or returns malformed data.
