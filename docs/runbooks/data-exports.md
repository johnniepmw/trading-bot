# Runbook: research data exports (owner)

Three owner-run scripts collect the market data the experiment platform's specs need
([plan](../exec-plans/active/2026-12-04-experiment-platform.md), step 0). All three run in
Google Cloud Shell from a fresh `git pull` of `main`, write to a new folder in your home
directory, and refuse a folder inside the repository. The data never enters the repo: upload
each folder to your private bucket and keep it there. Each export splits development and
hold-out data into `dev/` and `holdout/`; only a spec's single hold-out look reads `holdout/`.

Run them in `tmux` (`tmux new -s export`; reattach with `tmux attach -t export`) so a closed
browser tab doesn't stop a long run.

## 1. EODHD history: Specs A and B (before the paid plan lapses in late December)
1. `cd ~/trading-bot && git pull`
2. `python3 scripts/export_history.py --list | tee ~/history-list-$(date +%F).txt`
   It uses Yahoo and the Bank of England only (no EODHD calls, no key) and prints, for every
   fund, its own line, its chosen proxies and its `candidate` symbols with first and last
   dates. Send the agent the file's contents: it is public market data, not account data.
3. The agent proposes proxies from first dates only (the spec's rule: an older fund on the
   same index, UK-listed first, else a US-listed one converted to pounds) and opens a PR moving
   them from `candidates` to `proxies`. Approve it with `/approve-risk <sha>` once you agree.
4. After that PR merges: `git pull`, then
   `python3 scripts/export_history.py --out ~/history-export-$(date +%F)` and paste the EODHD
   key at the hidden prompt. About 35 EODHD calls.
5. `gcloud storage cp -r ~/history-export-<date> gs://<your-private-bucket>/history-<date>`
6. If it refuses with data problems, send the agent the problem lines (they name symbols and
   dates, not account data). Don't use `--accept-problems` without agreeing it first.

## 2. Alpaca SPY minute bars: Spec C (free account)
1. Open a free account at alpaca.markets. A paper-trading account is enough: market-data
   keys come with it, and it can't move real money. It is separate from Trading 212.
2. In the paper account's dashboard, generate an API key. You get a Key ID and a Secret Key
   (the secret is shown once).
3. In Cloud Shell, set both without them reaching your shell history or the screen:
   ```
   read -rs APCA_API_KEY_ID && export APCA_API_KEY_ID        # paste the Key ID, press Enter
   read -rs APCA_API_SECRET_KEY && export APCA_API_SECRET_KEY  # paste the Secret Key, press Enter
   ```
   They last until the Cloud Shell session ends. Never put them in the repo, a file or Secret
   Manager: the bot doesn't use them.
4. `python3 scripts/export_spy_minutes.py --check` should print 5 daily bars.
5. `python3 scripts/export_spy_minutes.py --out ~/spy-export-$(date +%F)`: a few hundred
   requests, about 5 to 10 minutes.
6. `gcloud storage cp -r ~/spy-export-<date> gs://<your-private-bucket>/spy-<date>`
7. You can delete the Alpaca key afterwards; regenerate one if a re-export is needed.

## 3. Dukascopy EUR/USD minute bars: Spec D (no account)
1. `python3 scripts/export_eurusd_minutes.py --check` should print about 1,440 bid minutes.
2. `python3 scripts/export_eurusd_minutes.py --out ~/eurusd-export-$(date +%F)`: about 14,000
   small requests, roughly two hours. If it stops (network, closed tab), run the same command
   with a new `--out` folder: the cache in `~/dukascopy-cache` means it resumes where it stopped.
3. `gcloud storage cp -r ~/eurusd-export-<date> gs://<your-private-bucket>/eurusd-<date>`
4. `rm -rf ~/dukascopy-cache`: it holds hold-out data unsplit, and the export folder has all
   of it.

## If something fails
Every script exits with one `export failed:` line and writes nothing. A fetch error naming a
host means that site refused or timed out: wait and run again. Send the agent the error line.
