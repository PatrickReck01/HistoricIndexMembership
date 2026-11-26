"""Picking the right report for a date and reading a sector from it, against a fake EDGAR."""

from __future__ import annotations

import csv
from datetime import date
from pathlib import Path
from typing import Any

import pytest

from fakes import fake_client
from historic_index_membership.filings import Filing
from historic_index_membership.funds import FundSource
from historic_sector_membership.membership import (
    candidate_reports,
    get_sector_membership,
    list_sectors,
    read_sector_membership,
)

TRUST = "52848"
IT_FUND = FundSource(
    index_id="information_technology",
    index_name="Information Technology",
    priority=1,
    fund_ticker="VGT",
    fund_name="Vanguard Information Technology Index Fund",
    series_id=None,
    registrant_cik=TRUST,
    heading_pattern="INFORMATION TECHNOLOGY INDEX FUND",
    values_in_thousands=True,
    min_holdings=2,
    max_holdings=10,
)


def filing(period: date | None, filed: date, form: str = "N-Q", fund: FundSource = IT_FUND) -> Filing:
    """Build a filing with its report date already read.

    Args:
        period: Report date.
        filed: Filing date.
        form: EDGAR form type.
        fund: The fund.

    Returns:
        The filing.
    """
    return Filing(fund, form, filed, f"https://www.sec.gov/{period}-{form}-index.htm", period)


def test_reports_after_the_requested_date_are_never_used() -> None:
    reports = [
        filing(date(2010, 5, 31), date(2010, 7, 20)),
        filing(date(2010, 2, 28), date(2010, 4, 25), "N-CSRS"),
        filing(date(2010, 8, 31), date(2010, 10, 28), "N-CSR"),
        filing(None, date(2010, 3, 1)),
    ]
    ordered = candidate_reports(reports, date(2010, 6, 15))
    assert [report.period for report in ordered] == [date(2010, 5, 31), date(2010, 2, 28)]
    # The requested date itself counts as "on or before".
    assert candidate_reports(reports, date(2010, 8, 31))[0].period == date(2010, 8, 31)


def test_nport_reports_need_a_series_id() -> None:
    nport = filing(date(2020, 5, 31), date(2020, 7, 25), "NPORT-P")
    assert candidate_reports([nport], date(2020, 6, 30)) == []
    with_series = FundSource(**{**IT_FUND.__dict__, "series_id": "S000000001"})
    nport_with_series = filing(date(2020, 5, 31), date(2020, 7, 25), "NPORT-P", with_series)
    assert candidate_reports([nport_with_series], date(2020, 6, 30)) == [nport_with_series]


def schedule(*holdings: tuple[str, str, str]) -> str:
    """Write a minimal Vanguard-style trust report with an IT and a Materials section.

    Args:
        holdings: ``(name, shares, value in $000)`` rows of the IT fund.

    Returns:
        The HTML document.
    """
    rows = "".join(
        f"<tr><td>*</td><td>{name}</td><td>{shares}</td><td>{value}</td></tr>"
        for name, shares, value in holdings
    )
    return (
        "<html><body><p>Information Technology Index Fund</p><p>Schedule of Investments</p>"
        f"<table>{rows}<tr><td>Total Investments (99.7%)</td><td>255,490</td></tr></table>"
        "<p>Materials Index Fund</p><p>Schedule of Investments</p>"
        "<table><tr><td>Alcoa Inc.</td><td>1,000</td><td>30</td></tr></table>"
        "</body></html>"
    )


def index_page(period: str, document: str, kind: str) -> str:
    """Write a filing index page with a report date and one document.

    Args:
        period: Report date, ``YYYY-MM-DD``.
        document: Document file name.
        kind: Document type, e.g. ``N-Q``.

    Returns:
        The HTML index page.
    """
    return (
        f'<div class="infoHead">Period of Report</div>\n<div class="info">{period}</div>'
        f'<tr><td><a href="/Archives/edgar/data/{TRUST}/{document}">{document}</a></td>'
        f"<td>{kind}</td></tr>"
    )


def fake_edgar() -> dict[str, Any]:
    """Canned EDGAR: a trust with a May N-Q (too short), a February N-CSRS and an August N-CSR.

    Returns:
        URL substring -> response.
    """
    submissions = {
        "filings": {
            "recent": {
                "form": ["N-CSR", "N-Q", "N-CSRS", "497K"],
                "filingDate": ["2010-10-28", "2010-07-20", "2010-04-25", "2010-04-01"],
                "accessionNumber": ["0001-10-3", "0001-10-2", "0001-10-1", "0001-10-0"],
            }
        }
    }
    return {
        "submissions/CIK0000052848.json": submissions,
        "0001-10-3-index.htm": index_page("2010-08-31", "aug.htm", "N-CSR"),
        "0001-10-2-index.htm": index_page("2010-05-31", "may.htm", "N-Q"),
        "0001-10-1-index.htm": index_page("2010-02-28", "feb.htm", "N-CSRS"),
        "aug.htm": schedule(("Future Corp.", "1", "1"), ("Later Inc.", "2", "2")),
        # Only one stock: below min_holdings, so the report is rejected.
        "may.htm": schedule(("Apple Inc.", "100", "25")),
        "feb.htm": schedule(("Apple Inc.", "100", "20"), ("Google Inc. Class A", "50", "26")),
    }


def test_the_latest_plausible_report_on_or_before_the_date_is_read() -> None:
    client = fake_client(fake_edgar())
    membership = read_sector_membership(client, [IT_FUND], date(2010, 6, 15))
    # May is rejected (one stock) and August lies after the date, so February is used.
    assert membership.report_date == date(2010, 2, 28)
    assert membership.form == "N-CSRS"
    assert [holding.name for holding in membership.holdings] == ["Apple Inc.", "Google Inc. Class A"]
    assert membership.holdings[0].value_usd == 20_000  # Vanguard reports $000


def test_no_readable_report_raises() -> None:
    client = fake_client(fake_edgar())
    with pytest.raises(LookupError):
        read_sector_membership(client, [IT_FUND], date(2010, 1, 15))


def test_membership_is_written_one_row_per_stock(tmp_path: Path) -> None:
    membership = read_sector_membership(fake_client(fake_edgar()), [IT_FUND], date(2010, 6, 15))
    path = membership.to_csv(tmp_path / "out" / "it.csv")
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert [row["name"] for row in rows] == ["Apple Inc.", "Google Inc. Class A"]
    assert rows[0]["report_date"] == "2010-02-28"
    assert rows[0]["requested_date"] == "2010-06-15"


def test_the_bundled_table_covers_the_ten_vanguard_sector_funds() -> None:
    sectors = list_sectors()
    assert len(sectors) == 10
    assert sectors["information_technology"] == "Information Technology"


def test_an_unknown_sector_is_refused_before_any_request() -> None:
    with pytest.raises(ValueError, match="unknown sector"):
        get_sector_membership("real_estate", "2010-06-15", user_agent="Test test@example.com")
