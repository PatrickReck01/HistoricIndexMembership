"""Joining wrapped names, on lines copied from Vanguard's 2008-2013 sector fund reports."""

from __future__ import annotations

from historic_sector_membership.reports import NOT_A_STOCK, merge_wrapped_names

HEADING = "FINANCIALS INDEX FUND"


def test_names_the_index_parser_leaves_split_are_joined() -> None:
    lines = [
        "Comerica Inc. | 96,433 | 3,938",
        "Huntington Bancshares",
        "Inc. | 433,592 | 3,573",
        "Level 3",
        "Communications, Inc. | 1,372,886 | 3,062",
        "Liberty Media Corp.\u2013",
        "Capital Series A | 11,195 | 1,300",
        "* ADC",
        "Telecommunications, Inc. | 27,589 | 377",
        "VASCO Data Security",
        "International, Inc. | 6,593 | 73",
    ]
    assert merge_wrapped_names(lines, HEADING) == [
        "Comerica Inc. | 96,433 | 3,938",
        "Huntington Bancshares Inc. | 433,592 | 3,573",
        "Level 3 Communications, Inc. | 1,372,886 | 3,062",
        "Liberty Media Corp.\u2013 Capital Series A | 11,195 | 1,300",
        "ADC Telecommunications, Inc. | 27,589 | 377",
        "VASCO Data Security International, Inc. | 6,593 | 73",
    ]


def test_a_name_wrapped_over_three_lines_is_joined() -> None:
    lines = ["Telephone & Data", "Systems, Inc.\u2014Special", "Common Shares | 38,179 | 1,646"]
    assert merge_wrapped_names(lines, HEADING) == [
        "Telephone & Data Systems, Inc.\u2014Special Common Shares | 38,179 | 1,646"
    ]


def test_a_page_break_inside_a_name_is_stepped_over() -> None:
    lines = ["World Wrestling", "16", "Financials Index Fund", "Entertainment, Inc. | 1,412 | 13"]
    assert merge_wrapped_names(lines, HEADING) == [
        "16",
        "Financials Index Fund",
        "World Wrestling Entertainment, Inc. | 1,412 | 13",
    ]


def test_headings_dates_and_wrapped_industry_headings_are_left_alone() -> None:
    lines = [
        "Financials Index Fund",
        "Schedule of Investments",
        "November 30, 2006",
        "Common Stocks (99.7%)",
        "Semiconductors & Semiconductor",
        "Equipment (11.7%)",
        "Software (21.6%)",
        "Adobe Systems Inc. | 1,000 | 40",
    ]
    assert merge_wrapped_names(lines, HEADING) == lines


def test_contingent_value_rights_are_not_stocks_but_cvr_energy_is() -> None:
    assert NOT_A_STOCK.search("Cubist Pharmaceuticals, Inc. CVR")
    assert NOT_A_STOCK.search("Cubist Pharmaceutic-CVR")
    assert not NOT_A_STOCK.search("CVR Energy Inc.")
