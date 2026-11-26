"""Shared test setup: no EDGAR pacing or retry waits, since the tests run offline."""

from __future__ import annotations

import pytest

from historic_index_membership import filings
from historic_index_membership.net import RateLimiter


@pytest.fixture(autouse=True)
def no_edgar_waits(monkeypatch: pytest.MonkeyPatch) -> None:
    """Skip the company-browser pacing and the half-minute retry waits of the filing lists.

    Args:
        monkeypatch: Pytest's monkeypatch.
    """
    monkeypatch.setattr(filings, "_BROWSER_PACE", RateLimiter(requests_per_second=0))
    monkeypatch.setattr(filings, "LISTING_RETRY_WAITS", ())
