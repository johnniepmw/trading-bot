"""Validation statistics for strategy specs (docs/strategies/trend-long-or-cash.md).

Research tooling only: `src` never imports this. Standard library only.
Sharpe ratios passed between functions are per period (daily) unless the name says
"annual". References: Bailey & López de Prado, "The Deflated Sharpe Ratio" (2014);
Politis & Romano, "The Stationary Bootstrap" (1994).
"""

from __future__ import annotations

import csv
import itertools
import math
import random
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from tradingbot.data.prices import DataError, validate_history
from tradingbot.domain.market import Bar, Instrument, price_money

TRADING_DAYS = 252
EULER_GAMMA = 0.5772156649015329
_NORMAL = statistics.NormalDist()


def max_drawdown(values: Sequence[float]) -> float:
    """Deepest fall from a running peak, as a positive fraction."""
    peak, worst = -math.inf, 0.0
    for value in values:
        peak = max(peak, value)
        worst = max(worst, 1 - value / peak)
    return worst


def returns_of(values: Sequence[float]) -> list[float]:
    return [b / a - 1 for a, b in itertools.pairwise(values)]


def annual_sharpe(returns: Sequence[float], risk_free_annual: float = 0.0) -> float:
    excess = [r - risk_free_annual / TRADING_DAYS for r in returns]
    if len(excess) < 2:  # noqa: PLR2004 - a standard deviation needs two points
        return 0.0
    sd = statistics.stdev(excess)
    return 0.0 if sd == 0 else statistics.fmean(excess) / sd * math.sqrt(TRADING_DAYS)


def _moments(returns: Sequence[float]) -> tuple[float, float, float]:
    """Per-period Sharpe, skewness and (non-excess) kurtosis."""
    mean, sd = statistics.fmean(returns), statistics.pstdev(returns)
    if sd == 0:
        return 0.0, 0.0, 3.0
    skew = statistics.fmean(((r - mean) / sd) ** 3 for r in returns)
    kurt = statistics.fmean(((r - mean) / sd) ** 4 for r in returns)
    return mean / statistics.stdev(returns), skew, kurt


def probabilistic_sharpe(sharpe: float, benchmark: float, *, n: int, skew: float, kurtosis: float) -> float:
    """Probability that the true per-period Sharpe exceeds `benchmark`, given n observations."""
    spread = math.sqrt(max(1e-12, 1 - skew * sharpe + (kurtosis - 1) / 4 * sharpe**2))
    return _NORMAL.cdf((sharpe - benchmark) * math.sqrt(n - 1) / spread)


def deflated_sharpe(
    returns: Sequence[float], trial_sharpes: Sequence[float], trials: int | None = None
) -> float:
    """Deflated Sharpe Ratio: the probabilistic Sharpe against the best Sharpe expected from
    `trials` unskilled trials (by default len(trial_sharpes)). `trial_sharpes` are every logged
    trial's per-period Sharpe, this one included; they give the spread. A pinned `trials`
    counts trials planned but not yet run, so it is never below the logged count."""
    sharpe, skew, kurt = _moments(returns)
    if trials is None:
        trials = len(trial_sharpes)
    elif trials < len(trial_sharpes):
        raise ValueError(f"trials pinned at {trials}, below the {len(trial_sharpes)} logged Sharpes")
    if trials < 2:  # noqa: PLR2004 - one trial: nothing to deflate against
        expected_max = 0.0
    else:
        spread = statistics.stdev(trial_sharpes)
        expected_max = spread * (
            (1 - EULER_GAMMA) * _NORMAL.inv_cdf(1 - 1 / trials)
            + EULER_GAMMA * _NORMAL.inv_cdf(1 - 1 / (trials * math.e))
        )
    return probabilistic_sharpe(sharpe, expected_max, n=len(returns), skew=skew, kurtosis=kurt)


def stationary_bootstrap(
    returns: Sequence[float], *, mean_block: int, samples: int, seed: int
) -> list[list[float]]:
    """Resampled return paths that keep runs of consecutive days (mean length `mean_block`),
    so volatility clustering survives. Seeded, so results are repeatable."""
    rng = random.Random(seed)  # noqa: S311 - statistics, not security
    n, paths = len(returns), []
    for _ in range(samples):
        index, path = rng.randrange(n), list[float]()
        while len(path) < n:
            path.append(returns[index])
            index = rng.randrange(n) if rng.random() < 1 / mean_block else (index + 1) % n
        paths.append(path)
    return paths


def drawdown_quantile(
    returns: Sequence[float], *, q: float, samples: int = 5000, seed: int = 0, mean_block: int = 20
) -> float:
    """The q-quantile of maximum drawdown across bootstrapped paths (0 < q <= 1)."""
    if not 0 < q <= 1:
        raise ValueError(f"q must be in (0, 1], got {q}")
    depths = sorted(
        max_drawdown(list(itertools.accumulate(path, lambda v, r: v * (1 + r), initial=1.0)))
        for path in stationary_bootstrap(returns, mean_block=mean_block, samples=samples, seed=seed)
    )
    return depths[min(len(depths) - 1, math.ceil(q * len(depths)) - 1)]


@dataclass(frozen=True)
class Window:
    start: date
    end: date
    sharpe: float
    max_drawdown: float


def _years_later(day: date, years: int) -> date:
    try:
        return day.replace(year=day.year + years)
    except ValueError:  # 29 February in a non-leap target year
        return date(day.year + years, 3, 1)


def rolling_windows(
    days: Sequence[date], equity: Sequence[float], *, years: int = 5, step_years: int | None = None
) -> list[Window]:
    """Windows of `years` years (parameters are fixed, so this is sub-period analysis, not
    walk-forward refitting). Consecutive and non-overlapping by default; with `step_years`,
    overlapping windows start at the first day and then every `step_years` after it."""
    if step_years is not None:
        return _stepped_windows(days, equity, years=years, step_years=step_years)
    windows, start = list[Window](), 0
    while True:
        first = days[start]
        target = _years_later(first, years)
        end = next((j for j in range(start, len(days)) if days[j] >= target), None)
        if end is None:
            return windows
        part = equity[start : end + 1]
        windows.append(Window(first, days[end], annual_sharpe(returns_of(part)), max_drawdown(part)))
        start = end


def _stepped_windows(
    days: Sequence[date], equity: Sequence[float], *, years: int, step_years: int
) -> list[Window]:
    windows, starts = list[Window](), [0]
    while True:
        target = _years_later(days[0], step_years * len(starts))
        nxt = next((j for j in range(len(days)) if days[j] >= target), None)
        if nxt is None:
            break
        starts.append(nxt)
    for start in starts:
        target = _years_later(days[start], years)
        end = next((j for j in range(start, len(days)) if days[j] >= target), None)
        if end is None:
            break
        part = equity[start : end + 1]
        windows.append(Window(days[start], days[end], annual_sharpe(returns_of(part)), max_drawdown(part)))
    return windows


def window_ending(days: Sequence[date], equity: Sequence[float], *, years: int = 5) -> Window | None:
    """The window of `years` years that ends on the last day (from the first day at least
    `years` before it), or None when the history is shorter."""
    target = _years_later(days[-1], -years)
    start = next((j for j in reversed(range(len(days))) if days[j] <= target), None)
    if start is None:
        return None
    part = equity[start:]
    return Window(days[start], days[-1], annual_sharpe(returns_of(part)), max_drawdown(part))


def monthly_returns(days: Sequence[date], equity: Sequence[float]) -> list[float]:
    """Calendar-month returns: each month's last value against the previous month's last
    value (the first month against the first value)."""
    last: dict[tuple[int, int], float] = {}
    for day, value in zip(days, equity, strict=True):
        last[(day.year, day.month)] = value
    values = [equity[0], *last.values()]
    return returns_of(values)


def longest_losing_run(returns: Sequence[float]) -> int:
    """The most consecutive negative returns."""
    best = run = 0
    for r in returns:
        run = run + 1 if r < 0 else 0
        best = max(best, run)
    return best


def longest_under_water(values: Sequence[float]) -> int:
    """The most consecutive periods spent below the previous peak."""
    peak, best, run = -math.inf, 0, 0
    for value in values:
        if value >= peak:
            peak, run = value, 0
        else:
            run += 1
            best = max(best, run)
    return best


DAYS_PER_MONTH = 21  # a bootstrapped path has no dates: months are 21-day blocks


def _quantile(values: list[int], q: float) -> int:
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, math.ceil(q * len(ordered)) - 1)]


def streak_quantiles(
    returns: Sequence[float], *, samples: int = 5000, seed: int = 0, mean_block: int = 20
) -> dict[str, int]:
    """Median and 95th percentile, across bootstrapped paths, of the longest run of losing
    months (21-day blocks) and the longest time under water (days)."""
    months, under = [], []
    for path in stationary_bootstrap(returns, mean_block=mean_block, samples=samples, seed=seed):
        values = list(itertools.accumulate(path, lambda v, r: v * (1 + r), initial=1.0))
        blocks = [
            math.prod(1 + r for r in path[i : i + DAYS_PER_MONTH]) - 1
            for i in range(0, len(path), DAYS_PER_MONTH)
        ]
        months.append(longest_losing_run(blocks))
        under.append(longest_under_water(values))
    return {
        "losing_months_median": _quantile(months, 0.5),
        "losing_months_p95": _quantile(months, 0.95),
        "under_water_median": _quantile(under, 0.5),
        "under_water_p95": _quantile(under, 0.95),
    }


def buy_and_hold(history: Mapping[Instrument, Sequence[Bar]], initial: float) -> list[float]:
    """The 1/N buy-and-hold benchmark, bought at the closes of the first day all assets trade."""
    closes = {
        i: {b.day: float(price_money(i, b.close).to_gbp().amount) for b in bars}
        for i, bars in history.items()
    }
    common = sorted(set.intersection(*(set(c) for c in closes.values())))
    shares = {i: initial / len(closes) / c[common[0]] for i, c in closes.items()}
    return [sum(shares[i] * c[d] for i, c in closes.items()) for d in common]


def log_trial(  # noqa: PLR0913 - one trial's record
    path: Path,
    name: str,
    params: Mapping[str, object],
    *,
    sharpe: float,
    days: int,
    config: str,
    costs: str,
    note: str = "",
) -> None:
    """Append one trial to the trial log (its count feeds the Deflated Sharpe Ratio). `config`
    names the parameter set and `costs` the cost level, so the distinct configurations can be
    counted mechanically; a rerun after a fix is a new row with its reason in `note`."""
    if not path.exists():
        path.write_text(
            "| trial | config | costs | params | per-day sharpe | days | note |\n"
            "|---|---|---|---|---|---|---|\n"
        )
    with path.open("a") as log:
        log.write(f"| {name} | {config} | {costs} | {dict(params)} | {sharpe:.6f} | {days} | {note} |\n")


# Opens and closes must be adjusted the same way. A raw open next to an adjusted close is a
# common export mistake that would fake large losses on every backtest fill.
MAX_OPEN_CLOSE_GAP = 0.20


def load_bars_csv(path: Path, instrument: Instrument) -> list[Bar]:
    """Read `date,open,close[,currency]` rows (adjusted prices, quote currency) and validate
    them. A `currency` other than the instrument's is refused (pounds vs pence is 100x)."""
    with path.open(newline="") as file:
        rows = list(csv.DictReader(file))
    for row in rows:
        if row.get("currency", instrument.currency.value) != instrument.currency.value:
            raise DataError(f"{path.name}: currency {row['currency']} is not {instrument.currency.value}")
    bars = [
        Bar(instrument, date.fromisoformat(row["date"]), open=float(row["open"]), close=float(row["close"]))
        for row in rows
    ]
    for bar in bars:
        if abs(bar.open / bar.close - 1) > MAX_OPEN_CLOSE_GAP:
            raise DataError(f"{instrument.ticker} {bar.day}: open and close not adjusted alike")
    return list(validate_history(instrument, bars))
