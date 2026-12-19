"""Turn-of-the-month (Spec B, docs/strategies/turn-of-month.md; ADR-0022) as a strategy plug-in.

The equity sleeve is held from the open of day -1 (the month's last trading day) to the open
of day +4 (the fourth trading day of the next month), at 25% a fund, and in cash otherwise.
Days are numbered on the run's calendar. A decision falls on the session before each open, so
the rule needs only the calendar, never prices. Pure: everything comes from the `MarketView`.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from tradingbot.domain.market import Instrument
from tradingbot.strategy.base import Detail, MarketView, Targets

MAX_DAYS = 6  # entry no earlier than day -6 and exit no later than day +6: the window stays a turn
MID_MONTH = 15  # a decision up to the 15th closes the window; a later one opens it


@dataclass(frozen=True)
class TurnParams:
    """The spec's rule by default; other values exist only for its logged neighbours."""

    entry: int = -1  # buy at the open of this day: -1 is the month's last trading day
    exit: int = 4  # sell at the open of this trading day of the next month
    weight: float = 0.25  # each sleeve fund's share of equity at entry

    def __post_init__(self) -> None:
        if not (-MAX_DAYS <= self.entry <= -1 and 2 <= self.exit <= MAX_DAYS and 0 < self.weight <= 1):  # noqa: PLR2004 - exit decided on day +1 at the earliest
            raise ValueError(
                f"turn-of-month: entry -1 to -{MAX_DAYS}, exit 2 to {MAX_DAYS}, weight in (0, 1] ({self})"
            )


def _months(sessions: Sequence[date]) -> list[list[date]]:
    months: dict[tuple[int, int], list[date]] = {}
    for day in sorted(sessions):
        months.setdefault((day.year, day.month), []).append(day)
    return list(months.values())


@dataclass(frozen=True)
class TurnStrategy:
    params: TurnParams = TurnParams()

    @property
    def name(self) -> str:
        return "turn-of-month"

    def warmup_closes(self) -> int:
        return 1

    def decision_days(self, sessions: Sequence[date]) -> set[date]:
        """The session before each entry open, in every month the calendar finishes, and the
        session before each exit open."""
        p, months, days = self.params, _months(sessions), set[date]()
        for k, month in enumerate(months):  # a partial first month can't put either on the wrong side
            if k < len(months) - 1 and len(month) > -p.entry and month[p.entry - 1].day > MID_MONTH:
                days.add(month[p.entry - 1])
            if len(month) >= p.exit - 1 and month[p.exit - 2].day <= MID_MONTH:
                days.add(month[p.exit - 2])
        return days

    def targets(self, view: MarketView) -> Targets:
        entering = view.as_of.day > MID_MONTH
        weights = {i: (self.params.weight if entering and view.bars(i) else 0.0) for i in view.instruments}
        details: dict[Instrument, dict[str, Detail]] = {
            i: {"window": "open" if entering else "closed"} for i in view.instruments
        }
        return Targets(weights, details)
