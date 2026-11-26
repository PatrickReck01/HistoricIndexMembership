"""The stocks of a GICS sector on one date, read from a sector fund's SEC holdings report.

A sector index fund such as Vanguard's Information Technology Index Fund (VGT) holds every
stock of its sector index. Its holdings on a report date are therefore the sector's members
on that date. For a requested date, the latest report dated on or before it is used, so the
result never looks ahead; it can be up to one reporting interval (about three months) old.

The EDGAR client, the filing lists and the holdings parser come from the
``historic_index_membership`` package next door and are used unchanged.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path

import structlog

from historic_index_membership.config import load_settings
from historic_index_membership.filings import Filing, list_filings, read_filing_index
from historic_index_membership.funds import FundSource, load_index_funds
from historic_index_membership.holdings import Holding
from historic_index_membership.net import CachedHttpClient, edgar_client
from historic_sector_membership.reports import parse_report

log = structlog.get_logger(__name__)

DEFAULT_SECTOR_FUNDS_CSV = Path(__file__).resolve().parent / "data" / "sector_funds.csv"
# How far before the requested date reports are looked for. Two quarters, so that one
# unreadable report still leaves an older one to fall back on.
LOOKBACK = timedelta(days=200)
# A report is filed up to 70 days after the date it describes, so a report dated before the
# requested date may have been filed after it.
MAX_FILING_LAG = timedelta(days=75)


@dataclass(frozen=True)
class SectorMembership:
    """The members of one sector, as read from one fund report.

    Attributes:
        sector: Sector id, e.g. ``information_technology``.
        sector_name: Readable sector name, e.g. ``Information Technology``.
        requested_date: The date the membership was asked for.
        report_date: Date the holdings describe, on or before ``requested_date``.
        fund: The fund the report belongs to, e.g. ``"Vanguard Information Technology
            Index Fund (VGT)"``.
        form: EDGAR form type of the report.
        filing_url: The filing's EDGAR index page.
        holdings: The common stocks the fund held on ``report_date``.
    """

    sector: str
    sector_name: str
    requested_date: date
    report_date: date
    fund: str
    form: str
    filing_url: str
    holdings: list[Holding]

    def to_csv(self, path: str | Path) -> Path:
        """Write one row per member stock.

        Args:
            path: Output file; parent directories are created.

        Returns:
            The path written.
        """
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.writer(handle)
            writer.writerow(
                ["sector", "requested_date", "report_date", "name", "shares", "value_usd",
                 "cusip", "fund", "form", "filing_url"]
            )
            for holding in self.holdings:
                writer.writerow(
                    [self.sector, self.requested_date, self.report_date, holding.name,
                     holding.shares, holding.value_usd, holding.cusip, self.fund, self.form,
                     self.filing_url]
                )
        return path


def load_sector_funds(path: str | Path | None = None) -> dict[str, list[FundSource]]:
    """Read the sector -> fund table.

    The table has the same columns as the index package's ``index_funds.csv``, with
    ``index_id`` / ``index_name`` holding the sector id and name.

    Args:
        path: CSV file; the bundled ``data/sector_funds.csv`` when omitted.

    Returns:
        Sector id -> its funds in priority order.
    """
    return load_index_funds(path or DEFAULT_SECTOR_FUNDS_CSV)


def list_sectors(path: str | Path | None = None) -> dict[str, str]:
    """List the sectors the fund table covers.

    Args:
        path: CSV file; the bundled one when omitted.

    Returns:
        Sector id -> readable sector name.
    """
    return {sector: funds[0].index_name for sector, funds in load_sector_funds(path).items()}


def candidate_reports(filings: list[Filing], on: date) -> list[Filing]:
    """Order a fund's reports for a requested date: latest report date on or before it first.

    Args:
        filings: The fund's filings with ``period`` filled in.
        on: The requested date.

    Returns:
        Filings dated on or before ``on``, newest first. A fund files the same report date
        at most once per form; if two filings share a date, the later-filed one comes first.
        NPORT-P filings are left out for a fund without a series id, because its trust's
        list mixes in the NPORT-P reports of every other fund of the trust.
    """
    usable = [
        filing
        for filing in filings
        if filing.period is not None
        and filing.period <= on
        and (filing.form != "NPORT-P" or filing.fund.series_id is not None)
    ]
    return sorted(usable, key=lambda filing: (filing.period, filing.filing_date), reverse=True)


def read_sector_membership(
    client: CachedHttpClient, funds: list[FundSource], on: date
) -> SectorMembership:
    """Read a sector's members on a date from the latest usable fund report.

    Funds are tried in priority order. For each, its reports dated on or before ``on`` are
    tried newest first, and the first one with a plausible number of stocks is used.

    Args:
        client: EDGAR client.
        funds: The sector's funds, in priority order.
        on: The requested date.

    Returns:
        The membership.

    Raises:
        LookupError: If no fund has a readable report in the look-back window.
    """
    for fund in funds:
        filings = list_filings(client, fund, on - LOOKBACK, on + MAX_FILING_LAG)
        for filing in filings:
            read_filing_index(client, filing)
        for filing in candidate_reports(filings, on):
            assert filing.period is not None  # guaranteed by candidate_reports
            holdings = parse_report(client, filing)
            if fund.min_holdings <= len(holdings) <= fund.max_holdings:
                log.info(
                    "sector.report_used",
                    fund=fund.label,
                    form=filing.form,
                    period=str(filing.period),
                    stocks=len(holdings),
                )
                return SectorMembership(
                    sector=fund.index_id,
                    sector_name=fund.index_name,
                    requested_date=on,
                    report_date=filing.period,
                    fund=fund.label,
                    form=filing.form,
                    filing_url=filing.index_url,
                    holdings=holdings,
                )
            log.info(
                "sector.report_rejected",
                fund=fund.label,
                form=filing.form,
                period=str(filing.period),
                stocks=len(holdings),
            )
    raise LookupError(
        f"no readable report of {funds[0].index_name} dated between {on - LOOKBACK} and {on}"
    )


def get_sector_membership(
    sector: str,
    on: date | str,
    user_agent: str | None = None,
    cache_dir: str | Path | None = None,
    funds_csv: str | Path | None = None,
) -> SectorMembership:
    """Get the stocks of a sector on a date.

    Args:
        sector: Sector id from the fund table, e.g. ``information_technology``.
        on: The date, as a ``date`` or ``"YYYY-MM-DD"``.
        user_agent: SEC contact string; read from ``SEC_USER_AGENT`` or ``.env`` when omitted.
        cache_dir: Cache directory for EDGAR responses; ``cache`` when omitted.
        funds_csv: Sector -> fund table; the bundled one when omitted.

    Returns:
        The membership from the latest report dated on or before ``on``.

    Raises:
        ValueError: If the sector is not in the fund table.
        LookupError: If no report could be read.
    """
    day = on if isinstance(on, date) else date.fromisoformat(on)
    table = load_sector_funds(funds_csv)
    if sector not in table:
        raise ValueError(f"unknown sector {sector!r}; available: {', '.join(table)}")
    settings = load_settings(user_agent, cache_dir)
    with edgar_client(settings) as client:
        return read_sector_membership(client, table[sector], day)


if __name__ == "__main__":
    sector = "information_technology"
    on = "2010-06-15"
    output_file = "output/information_technology_2010-06-15.csv"

    membership = get_sector_membership(sector, on)
    membership.to_csv(output_file)
    print(
        f"{membership.sector_name} on {membership.requested_date}: "
        f"{len(membership.holdings)} stocks from the {membership.form} dated "
        f"{membership.report_date} ({membership.fund})"
    )
    print(f"Saved to {output_file}")
