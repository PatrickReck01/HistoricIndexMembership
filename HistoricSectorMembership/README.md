# Historic Sector Membership

The stocks of a GICS sector on a given date, read for free from the SEC holdings reports of
Vanguard's sector index funds.

```python
from historic_sector_membership import get_sector_membership

membership = get_sector_membership("information_technology", "2010-06-15")
membership.to_csv("output/information_technology_2010-06-15.csv")
```

## How it works

Each Vanguard sector fund (VGT, VFH, VHT, ...) fully replicates an MSCI US Investable Market
sector index, which covers large, mid and small caps. Its holdings on a report date are
therefore the members of that GICS sector on that date.

For a requested date, the **latest report dated on or before it** is used. There is no
look-ahead, but the result can be up to one reporting interval old. If that report cannot be
parsed or has an implausible number of stocks, the one before it is used.

The funds' fiscal year ends in August, so there is a complete holdings list for every quarter:

| Report date | Form | Filed |
|---|---|---|
| Nov 30 | N-Q | January |
| end of Feb | N-CSRS (semi-annual report) | April |
| May 31 | N-Q | July |
| Aug 31 | N-CSR (annual report) | October |

From 2019, NPORT-P (structured XML) replaces these forms. Before 2019 the reports are HTML,
and all sector funds are in one document per filing. The HTML is the typeset shareholder
report, where long names wrap over two or three table rows; [`reports.py`](src/historic_sector_membership/reports.py)
joins them before the index package's parser reads the schedule. On 80 reports from
2006–2013 (about 20,000 names) this cut names left as fragments ("Inc.", "Class A") from 55
to none. Contingent value rights (CVRs) are dropped, as they are not stocks.

The output contains the fund's names for the stocks, not tickers or CIKs. Match them with a
ticker matcher afterwards.

## Sectors

The fund table is [`sector_funds.csv`](src/historic_sector_membership/data/sector_funds.csv),
in the same format as the index package's `index_funds.csv`:

| Sector id | Fund |
|---|---|
| `consumer_discretionary` | VCR |
| `consumer_staples` | VDC |
| `energy` | VDE |
| `financials` | VFH |
| `health_care` | VHT |
| `industrials` | VIS |
| `information_technology` | VGT |
| `materials` | VAW |
| `communication_services` | VOX |
| `utilities` | VPU |

All funds exist since January 2004.

> ⚠️ **GICS changed over time, and the output follows GICS as it was on the report date.**
>
> - **September 2016:** Real Estate became its own sector. Before that, REITs were in
>   Financials. Real Estate is not covered here: Vanguard's REIT fund (VNQ) held only REITs
>   until 2018 and is filed by a different trust.
> - **September 2018:** Telecommunication Services became Communication Services and gained
>   media and internet companies from IT and Consumer Discretionary (Alphabet, Meta, Netflix,
>   Disney). Until then, Alphabet and Meta are in Information Technology.
> - **March 2023:** Visa, Mastercard and other payment companies moved from IT to Financials.

## Setup

The package builds on the `historic_index_membership` package in `../src` and imports it
unchanged. It is not installed. Run it from this folder with both source folders on the path:

```bash
PYTHONPATH=src:../src python -m historic_sector_membership.membership
```

EDGAR needs a contact identity: set `SEC_USER_AGENT="Your Name you@example.com"` in the
environment or in a `.env` file (see `../.env.example`).

Tests, lint and type checks, from this folder:

```bash
pytest && ruff check . && mypy
```
