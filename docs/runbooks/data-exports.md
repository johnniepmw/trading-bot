# Runbook: research data exports (owner)

Owner-run scripts collect the market data the experiment platform's specs need
([plan](../exec-plans/active/2026-12-04-experiment-platform.md), step 0). All of them run in
Google Cloud Shell from a fresh `git pull` of `main`, write to a new folder in your home
directory, and refuse a folder inside the repository. The data never enters the repo: upload
each folder to your private bucket and keep it there. Each export splits development and
hold-out data into `dev/` and `holdout/`; only a spec's single hold-out look reads `holdout/`.

Keep the 2026-11 development export in the bucket: trials 1 and 2 must replay on exactly that
export (its manifest hash is pinned in `experiments/trial-1.toml` and `trial-2.toml`), never on a new one.

If a run is killed mid-way, a hidden `.history-export-*`, `.spy-export-*` or `.eurusd-export-*`
folder may remain beside the output folder: delete it (`rm -rf ~/.*-export-*`); it may hold
hold-out data.

Run them in `tmux` (`tmux new -s export`; reattach with `tmux attach -t export`) so a closed
browser tab doesn't stop a long run.

## 1. EODHD history: Specs A and B (before the paid plan lapses in late December)
1. `cd ~/trading-bot && git pull`
2. `python3 scripts/export_history.py --list | tee ~/history-list-$(date +%F).txt`
   It uses Yahoo and the Bank of England only (no EODHD calls, no key) and prints, for every
   fund, its own line, its chosen proxies and its `candidate` symbols with first and last
   dates, and the GBP/USD and Bank Rate ranges. Send the agent the file's contents: it is
   public market data, not account data. Do this soon: it also proves the Bank of England
   site answers the script, which the export depends on.
3. The agent proposes proxies from first dates only (the spec's rule: an older fund on the
   same index, UK-listed first, else a US-listed one converted to pounds), fixes any symbol
   that failed or any `distributing` flag the implied yields contradict, and replaces the
   commodity bucket's line if it isn't in pounds. It opens one PR for all of it. Approve it with
   `/approve-risk <sha>` once you agree.
   Done for the 2026-12-05 run: `docs/exec-plans/completed/2026-12-05-proxy-choice.md`.
4. After that PR merges: `git pull`, then
   `python3 scripts/export_history.py --out ~/history-export-$(date +%F)` and paste the EODHD
   key at the hidden prompt. About 30 EODHD calls. As ADR-0018 requires, run it only after a
   completed 07:15 prod run and never on a month end's action day. With an expired (free-plan)
   key it stops after the first fund rather than spending prod's 20 daily calls.
5. `gcloud storage cp -r ~/history-export-<date> gs://<your-private-bucket>/history-<date>`
6. If it refuses with data problems, send the agent the problem lines (they name symbols and
   dates, not account data). Don't use `--accept-problems` without agreeing it first. Agreed by
   the owner on PR #100 (2026-12-05): if every problem says EODHD's history "has no Yahoo data to
   check it" (Yahoo's London data starts in 2009), rerun into a new folder with
   `--accept-problems`. A few EODHD opens far from their closes (seen in older LSE data, handled in
   any year) are replaced by the close and listed under `bad_opens` in the manifest; more than 1%
   of a series, or such a day whose close also jumped over 20%, is a problem to send the agent.
   IWDP's total return is rebuilt from EODHD's dividend list: its manifest source has a
   `dividends` entry (count, currencies, EODHD's own implied yield) and an `implied_yield` of
   roughly 3% a year. A refusal ending "(a unit error?)" stops the export; send it to the agent.

## 2. Alpaca SPY minute bars: Spec C (free account)
1. Open a free account at alpaca.markets. A paper-trading account is enough: market-data
   keys come with it, and it can't move real money. It is separate from Trading 212.
2. In the paper account's dashboard, generate an API key. You get a Key ID and a Secret Key
   (the secret is shown once).
3. `python3 scripts/export_spy_minutes.py --check` asks for the Key ID and then the Secret
   Key at hidden prompts (paste each, press Enter; nothing is shown or kept in shell history),
   and should print 5 daily bars. Never put the keys in the repo, a file or Secret Manager:
   the bot doesn't use them.
4. `python3 scripts/export_spy_minutes.py --out ~/spy-export-$(date +%F)`, pasting both again:
   a few hundred requests, about 5 to 10 minutes.
5. `gcloud storage cp -r ~/spy-export-<date> gs://<your-private-bucket>/spy-<date>`
6. You can delete the Alpaca key afterwards; regenerate one if a re-export is needed.

The script also reads `APCA_API_KEY_ID` and `APCA_API_SECRET_KEY` if they are set, but the
prompt is the safer route: `docs/security.md` keeps secrets out of environment variables,
because every later command in that shell inherits them. If you set them anyway, run
`unset APCA_API_KEY_ID APCA_API_SECRET_KEY` straight after the export.

## 3. OANDA EUR/USD minute bars: Spec D (free practice account)
Dukascopy, the first source, refuses the owner's address (2026-12-14), so Spec D uses OANDA
([plan](../exec-plans/active/2026-12-19-oanda-eurusd-export.md)). The script only reads price
candles, and only from the practice (demo) host: it can't see or touch any account.
1. Open a free **practice** (demo) account at oanda.com. It is separate from Trading 212 and IG.
2. In the practice account, open *Manage API Access* (under your profile or *My Services*) and
   generate a personal access token. Copy it; you can regenerate it later. Never send it to the
   agent or put it in the repo, a file or Secret Manager: the bot doesn't use it.
3. `cd ~/trading-bot && git pull`, then `python3 scripts/export_oanda_minutes.py --check`
   and paste the token at the hidden prompt. It prints two lines: one Thursday's minute count
   (expect 1,200 to 1,440: OANDA leaves out minutes without a tick) and the first minute OANDA has on or after 2008-01-01. Send the agent
   both lines: they are public market data. If the first minute is later than 2008-01-02,
   stop there: Spec D's development window needs a decision.
4. `python3 scripts/export_oanda_minutes.py --out ~/eurusd-export-$(date +%F)` (in `tmux`),
   pasting the token again: about 6,900 small requests, roughly 90 minutes. It prints a line
   a month (about every 25 seconds), with the days done, the time so far and an estimate of
   the time left. If it stops (network, closed tab), run the same command again: the cache in
   `~/oanda-cache` means it resumes where it stopped. Its first line then says `resuming: N
   already in ~/oanda-cache`, and the months it already had show as from the cache, with
   nothing downloaded.
5. `gcloud storage cp -r ~/eurusd-export-<date> gs://<your-private-bucket>/eurusd-<date>`
6. `rm -rf ~/oanda-cache`: it holds hold-out data unsplit, and the export folder has all of
   it. You can revoke the token afterwards.

If it refuses with data problems, send the agent the problem lines (dates and counts, no
account data). Don't use `--accept-problems` without agreeing it first.

`scripts/export_eurusd_minutes.py` (Dukascopy) is kept until the OANDA export is uploaded.

## If something fails
Every script exits with one `export failed:` line and writes nothing. A fetch error naming a
host means that site refused or timed out: wait and run again. Send the agent the error line.
