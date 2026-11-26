"""Reading a sector fund's stocks from one report, with extra repair of wrapped names.

The index package's parser is used unchanged. Vanguard's semi-annual and annual reports
(N-CSRS, N-CSR) print names in narrow columns, and a long name wraps onto a second or third
table row: ``Huntington Bancshares`` / ``Inc. | 433,592 | 3,573``. The index package's parser
merges most of these, but not when the first line contains a word it treats as a table
heading ("Bancshares" contains "shares", "VASCO Data Security"), a digit ("Level 3"), a
dash ("Liberty Media Corp." followed by an en dash), is written in capitals ("ADC"), when a
name wraps over three lines, or when a page break with page number and fund heading falls
inside the name.
Those names would be read as their last line alone ("Inc.", "Class A").

:func:`merge_wrapped_names` therefore joins such lines before the index package's parser
sees them. A Vanguard schedule line is either a holding (name, shares and value cells), an
industry heading ending in its weight (``Software (21.6%)``) or page furniture, so a short
name-only line directly before a holding can only be the start of that holding's name.
"""

from __future__ import annotations

import re

from historic_index_membership.filings import Filing
from historic_index_membership.holdings import (
    Holding,
    document_lines,
    fund_section,
    parse_holding_line,
    parse_holdings,
)
from historic_index_membership.net import CachedHttpClient

# Lines that can be the first (or middle) part of a wrapped name: letters, digits and the
# punctuation company names use, at most 60 characters.
NAME_PART = re.compile(r"[*]?\s*[A-Za-z0-9][A-Za-z0-9&.,'\u2019/()\-\u2013\u2014 ]{0,59}")
# Name-only lines that are not part of a name: industry headings with their weight, table
# headings, report titles and report dates ("November 30, 2006").
NOT_A_NAME_PART = re.compile(
    r"\(\d+(\.\d+)?%\)|(?i:\b(index fund|schedule of investments|statement of net assets"
    r"|financial statements|continued|unaudited|market value|shares|as of)\b)"
    r"|\b(January|February|March|April|May|June|July|August|September|October|November"
    r"|December) \d{1,2}, \d{4}\b"
)
# Page furniture that can sit between the two halves of a name at a page break: the page
# number and the fund heading repeated at the top of the next page.
PAGE_NUMBER = re.compile(r"\d{1,4}")
# Most lines a name is wrapped over before its holding line.
MAX_NAME_PARTS = 3
# Positions that are not stocks but are written like one: contingent value rights, which
# Vanguard names after the company ("Cubist Pharmaceuticals, Inc. CVR"). A CVR at the start
# of a name is a company: CVR Energy Inc.
NOT_A_STOCK = re.compile(r"\bCVRs?$|(?i:\bcontingent value rights?\b)")
_DOCUMENT_TYPE = re.compile(r"^(N-|EX-99)")
_NOT_A_SCHEDULE = re.compile(r"CERT|CODE|302|906")


def merge_wrapped_names(lines: list[str], heading: str) -> list[str]:
    """Join the lines of names wrapped over several table rows into their holding line.

    Args:
        lines: Output of the index package's ``document_lines``.
        heading: Regex of the fund's heading, as in the fund table.

    Returns:
        The lines, with each wrapped name's leading parts prepended to its holding line.
        Page numbers and fund headings found inside a wrapped name are kept, just before
        the merged line.
    """
    heading_pattern = re.compile(heading.replace(" ", r"\s*"), re.IGNORECASE)
    merged: list[str] = []
    parts: list[str] = []  # name parts waiting for their holding line
    furniture: list[str] = []  # page furniture seen while parts were waiting

    def flush() -> None:
        merged.extend(parts)
        merged.extend(furniture)
        parts.clear()
        furniture.clear()

    for line in lines:
        is_holding = parse_holding_line(line) is not None
        if parts and is_holding:
            merged.extend(furniture)
            merged.append(" ".join([*parts, line]))
            parts.clear()
            furniture.clear()
        elif parts and (PAGE_NUMBER.fullmatch(line) or heading_pattern.search(line)):
            furniture.append(line)
        elif (
            " | " not in line
            and NAME_PART.fullmatch(line)
            and not NOT_A_NAME_PART.search(line)
            and not heading_pattern.search(line)
            and not PAGE_NUMBER.fullmatch(line)
        ):
            if furniture or len(parts) == MAX_NAME_PARTS:
                flush()
            parts.append(line.lstrip("* ").strip())
        else:
            flush()
            merged.append(line)
    flush()
    return merged


def parse_report(client: CachedHttpClient, filing: Filing) -> list[Holding]:
    """Read a sector fund's common stocks from any of its holdings reports.

    NPORT-P is read by the index package as is. HTML and text reports are read like the
    index package's ``parse_schedule``, with :func:`merge_wrapped_names` applied first.

    Args:
        client: EDGAR client.
        filing: The filing, with ``documents`` filled in.

    Returns:
        The holdings of the longest schedule of the fund in any document of the filing,
        without contingent value rights.
    """
    if filing.form == "NPORT-P":
        return parse_holdings(client, filing)
    best: list[tuple[str, int, int]] = []
    for url, kind in filing.documents:
        if not _DOCUMENT_TYPE.match(kind) or _NOT_A_SCHEDULE.search(kind):
            continue
        lines = document_lines(client.fetch(url).text, is_text=url.lower().endswith(".txt"))
        lines = merge_wrapped_names(lines, filing.fund.heading_pattern)
        rows = fund_section(lines, filing.fund.heading_pattern)
        if len(rows) > len(best):
            best = rows
    scale = 1000 if filing.fund.values_in_thousands else 1
    return [
        Holding(name, shares, value * scale)
        for name, shares, value in best
        if not NOT_A_STOCK.search(name)
    ]
