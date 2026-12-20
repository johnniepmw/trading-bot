"""Close every ledger a test opened, so no SQLite connection outlives its test.

Import `closes_ledgers` into a test module (it is autouse there). Production closes its ledger
when the run releases the lock; many tests stop before that on purpose.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from tradingbot.ledger.store import Ledger


@pytest.fixture(autouse=True)
def closes_ledgers(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    opened: list[Ledger] = []
    real_open, real_create = Ledger.open, Ledger.create

    def tracked_open(path: Path) -> Ledger:
        opened.append(real_open(path))
        return opened[-1]

    def tracked_create(path: Path) -> Ledger:
        opened.append(real_create(path))
        return opened[-1]

    monkeypatch.setattr(Ledger, "open", staticmethod(tracked_open))
    monkeypatch.setattr(Ledger, "create", staticmethod(tracked_create))
    yield
    for ledger in opened:
        ledger.close()  # closing twice is harmless
