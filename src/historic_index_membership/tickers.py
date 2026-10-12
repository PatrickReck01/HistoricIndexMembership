"""The ticker a company traded under at the time, from its own filings.

Fund reports carry no tickers (NPORT-P carries CUSIPs, which EDGAR cannot map), and EDGAR's
``company_tickers.json`` only knows today's: of the S&P 400 / 600 members of mid-2013 about
half no longer trade, and some that do trade
under a later symbol (Alliance Data is BFH today, ADS then). Four places are tried, in
order, the first two in the 10-Ks filed closest to the company's time in the index:

1. **Cover page.** An XBRL 10-K tags the company's trading symbols (``dei:TradingSymbol``),
   and EDGAR renders that cover page as ``R1.htm``. Required since 2019, used by many
   companies before. Notes ("PEG21") and preferred shares ("NI PR B") are skipped; of
   several share classes, the one the fund holds is taken.
2. **XBRL file name.** Since 2009-2011 every 10-K carries an XBRL instance whose file name
   EDGAR's filer manual asks to start with the ticker -- ``ads-20121231.xml``; inline XBRL
   keeps the convention (``vrtx-20201231_htm.xml``). A company keeps its prefix after a
   ticker change, though (L3Harris still files as ``hrs``), and some never used their
   ticker (PSEG for PEG), so this only stands in when the cover page names no symbol.
3. **Today's ticker** for the same CIK, for a company that filed no XBRL 10-K but still
   trades.
4. **Press releases.** A company acquired before it ever filed XBRL still announced its
   earnings in 8-K exhibits, and a press release names its issuer with an exchange tag:
   "(NASDAQ: SYBS)", or "(NASDAQ - DBRN)". The most frequent
   exchange tag across the press releases closest to the date wins.

A symbol that is one of the company's tickers today with the punctuation removed is written
the way EDGAR writes it today ("BRKB" -> "BRK-B").
"""

from __future__ import annotations

import html
import re
from collections import Counter
from datetime import date
from typing import Any

import structlog

from historic_index_membership.config import FILING_INDEX_URL_TEMPLATE, SUBMISSIONS_URL_TEMPLATE
from historic_index_membership.filings import parse_filing_index
from historic_index_membership.net import CachedHttpClient
from historic_index_membership.sec import CompanyProfile

log = structlog.get_logger(__name__)

ANNUAL_FORMS = frozenset({"10-K", "10-K405", "10-KT", "20-F", "40-F"})
PRESS_RELEASE_FORMS = frozenset({"8-K"})
# XBRL became mandatory for the last filers in June 2011; nothing earlier than the first
# phase is worth probing.
XBRL_START = date(2009, 6, 15)
MAX_ANNUAL_REPORTS_PROBED = 3
# Press releases read, and 8-Ks looked at to find them (many 8-Ks carry no exhibit).
MAX_PRESS_RELEASES_READ = 4
MAX_8KS_PROBED = 12
# "ads-20121231.xml", "vrtx-20201231_htm.xml", "bll-20201231x10k_htm.xml".
_INSTANCE = re.compile(r'/([A-Za-z]{1,5})-\d{8}(?:[^/"]*_htm)?\.xml"')
# EDGAR's rendering of an XBRL filing's cover page.
COVER_PAGE_URL_TEMPLATE = "https://www.sec.gov/Archives/edgar/data/{cik}/{accession_nodash}/R1.htm"
# An index page listing an XBRL instance; only those filings have a rendered cover page.
_HAS_XBRL = re.compile(r"EX-101\.INS|XBRL INSTANCE", re.IGNORECASE)
# The value cell of a "Trading Symbol" row of the cover page.
_COVER_SYMBOL = re.compile(r"defref_dei_TradingSymbol.*?</td>\s*<td[^>]*>(.*?)</td>", re.S)
# A listed share: at most five letters with the class letter, which may follow a dot, dash
# or space ("BRK.B"). Longer values are not symbols (Nielsen tagged "NLSNNV" for NLSN).
_EQUITY_SYMBOL = re.compile(r"[A-Z]{1,5}|[A-Z]{1,4}[.\- ][A-Z]")
# "Berkshire Hathaway Inc. Class B", "Under Armour, Cl. A".
SHARE_CLASS = re.compile(r"\b(?:Cl\.?|Class)\s+([A-Z])\b", re.IGNORECASE)
# TickerMatcher's exchange tag ("(NYSE: ABC)"), also accepting a dash as the separator and the
# long Nasdaq market names that 2000s press releases used.
EXCHANGE_TAG = re.compile(
    r"\((?:NYSE|NASDAQ|Nasdaq|NasdaqGS|NasdaqGM|NasdaqCM|AMEX|NYSE Amex|NYSE American)"
    r"(?:\s+Global(?:\s+Select)?\s+Market)?\s*[:\-\u2013]\s*(?P<ticker>[A-Za-z][A-Za-z.]{0,5})\)"
)
_TAG = re.compile(r"<[^>]+>")


def ticker_from_index_page(page: str) -> str | None:
    """Read the ticker out of the XBRL instance file name on a filing index page.

    Args:
        page: A filing's ``...-index.htm`` page.

    Returns:
        The upper-cased prefix of the instance file, or None if the filing has none.
    """
    match = _INSTANCE.search(page)
    return match.group(1).upper() if match else None


def tickers_in_press_release(document: str, exchange_pattern: re.Pattern[str]) -> Counter[str]:
    """Count the exchange tags ("(NYSE: ABC)") in a press release.

    Args:
        document: The exhibit, HTML or plain text.
        exchange_pattern: Regex with a named group ``ticker``.

    Returns:
        Upper-cased tickers with their number of mentions.
    """
    text = html.unescape(_TAG.sub(" ", document))
    text = re.sub(r"\s+", " ", text)
    return Counter(match.group("ticker").upper() for match in exchange_pattern.finditer(text))


def symbols_from_cover_page(page: str) -> list[str]:
    """Read the listed-share symbols off a rendered XBRL cover page (``R1.htm``).

    Args:
        page: The cover page.

    Returns:
        Upper-cased symbols in the order the page lists them, without notes ("PEG21") and
        preferred shares ("NI PR B"); empty if the page tags none.
    """
    symbols: list[str] = []
    for cell in _COVER_SYMBOL.findall(page):
        text = html.unescape(_TAG.sub("", cell)).replace("\xa0", " ").upper()
        for part in re.split(r"[,;/]", text):
            symbol = part.strip()
            if _EQUITY_SYMBOL.fullmatch(symbol) and symbol not in symbols:
                symbols.append(symbol)
    return symbols


def _compact(symbol: str) -> str:
    """Drop everything but the letters of a symbol, so "BRK-B", "BRK.B" and "BRKB" compare equal.

    Args:
        symbol: A ticker.

    Returns:
        Its upper-cased letters.
    """
    return re.sub(r"[^A-Z]", "", symbol.upper())


def choose_symbol(
    symbols: list[str], share_class: str | None, prefix: str | None, tickers_today: list[str]
) -> str:
    """Pick the symbol of the share the fund holds from a cover page's symbols.

    Args:
        symbols: Symbols from :func:`symbols_from_cover_page`, not empty.
        share_class: Class letter the fund report names ("B" for "Class B"), or None.
        prefix: The XBRL file-name prefix of the same filing, or None.
        tickers_today: The company's tickers today, EDGAR's main one first.

    Returns:
        The symbol: the one of the fund's class; failing that, the company's main ticker
        today, the file-name prefix, or the first one listed, in that order.
    """
    if share_class:
        of_class = [symbol for symbol in symbols if _compact(symbol).endswith(share_class)]
        if len(of_class) == 1:
            return of_class[0]
        # The cover page names another class only (Berkshire's listed just BRKA before
        # 2019); the fund's class is the same symbol with its class letter.
        for symbol in symbols:
            wanted = _compact(symbol)[:-1] + share_class
            for ticker in tickers_today:
                if len(wanted) > 2 and _compact(ticker) == wanted:
                    return ticker
    for preferred in (tickers_today[:1], [prefix] if prefix else []):
        for symbol in symbols:
            if any(_compact(symbol) == _compact(other) for other in preferred):
                return symbol
    return symbols[0]


def spelled_as_today(symbol: str, tickers_today: list[str]) -> str:
    """Write a symbol the way EDGAR writes the company's ticker today, if it is one of them.

    Args:
        symbol: A symbol from a cover page or file name, e.g. ``"BRKB"`` or ``"BRK.B"``.
        tickers_today: The company's tickers today.

    Returns:
        Today's spelling (``"BRK-B"``), or the symbol unchanged.
    """
    return next(
        (ticker for ticker in tickers_today if _compact(ticker) == _compact(symbol)), symbol
    )


def _filings_of(payload: dict[str, Any], forms: frozenset[str]) -> list[tuple[date, str]]:
    """List the filings of some forms in one submissions document or page.

    Args:
        payload: The submissions JSON, or one of its older pages.
        forms: Form types to keep.

    Returns:
        ``(filing date, accession number)`` pairs.
    """
    table = payload.get("filings", {}).get("recent", payload)
    return [
        (date.fromisoformat(str(filed)), str(accession))
        for form, filed, accession in zip(
            table.get("form", []),
            table.get("filingDate", []),
            table.get("accessionNumber", []),
            strict=False,
        )
        if str(form) in forms and filed
    ]


class HistoricalTickers:
    """Looks up the ticker each CIK traded under around a date.

    Args:
        client: EDGAR client.
        ticker_today: CIK -> ticker today.
    """

    def __init__(self, client: CachedHttpClient, ticker_today: dict[str, str]) -> None:
        """Store the client and the fallback tickers.

        Args:
            client: EDGAR client.
            ticker_today: CIK -> ticker today.
        """
        self.client = client
        self.ticker_today = ticker_today
        self._tables: dict[str, list[dict[str, Any]]] = {}

    def _submission_tables(self, cik: str) -> list[dict[str, Any]]:
        """Fetch a CIK's submissions document and all its older pages, once per CIK.

        Args:
            cik: CIK without leading zeros.

        Returns:
            The documents, the main one first; empty if EDGAR has none.
        """
        if cik not in self._tables:
            self._tables[cik] = self._fetch_submission_tables(cik)
        return self._tables[cik]

    def _fetch_submission_tables(self, cik: str) -> list[dict[str, Any]]:
        """Fetch a CIK's submissions document and all its older pages.

        Args:
            cik: CIK without leading zeros.

        Returns:
            The documents, the main one first; empty if EDGAR has none.
        """
        template = SUBMISSIONS_URL_TEMPLATE
        try:
            payload: dict[str, Any] = self.client.fetch_json(template.format(cik=cik.zfill(10)))
        except Exception as error:  # a single missing filer must not stop a build
            log.warning("tickers.submissions_failed", cik=cik, error=str(error))
            return []
        tables = [payload]
        base = template.rsplit("/", 1)[0]
        for page in payload.get("filings", {}).get("files", []):
            try:
                tables.append(self.client.fetch_json(f"{base}/{page['name']}"))
            except Exception as error:  # an unreadable page only narrows the search
                log.warning("tickers.submissions_page_failed", cik=cik, error=str(error))
        return tables

    def _index_page(self, cik: str, accession: str) -> str | None:
        """Fetch a filing's index page.

        Args:
            cik: CIK without leading zeros.
            accession: Accession number with dashes.

        Returns:
            The page, or None if it could not be read.
        """
        url = FILING_INDEX_URL_TEMPLATE.format(
            cik=cik, accession_nodash=accession.replace("-", ""), accession=accession
        )
        try:
            return self.client.fetch(url).text
        except Exception as error:  # try the next filing
            log.warning("tickers.filing_index_failed", url=url, error=str(error))
            return None

    def _cover_page_symbols(self, cik: str, accession: str) -> list[str]:
        """Read the symbols off a filing's rendered XBRL cover page.

        Args:
            cik: CIK without leading zeros.
            accession: Accession number with dashes.

        Returns:
            The symbols; empty if the page tags none or could not be read.
        """
        url = COVER_PAGE_URL_TEMPLATE.format(cik=cik, accession_nodash=accession.replace("-", ""))
        try:
            return symbols_from_cover_page(self.client.fetch(url).text)
        except Exception as error:  # fall back to the file name
            log.warning("tickers.cover_page_failed", url=url, error=str(error))
            return []

    def _from_press_releases(self, cik: str, filings: list[tuple[date, str]]) -> str | None:
        """Read the issuer's ticker from the exchange tags in its 8-K press releases.

        Args:
            cik: CIK without leading zeros.
            filings: 8-Ks, closest to the date of interest first.

        Returns:
            The most frequent ticker, or None if no press release names one.
        """
        counts: Counter[str] = Counter()
        read = 0
        for _, accession in filings[:MAX_8KS_PROBED]:
            page = self._index_page(cik, accession)
            if page is None:
                continue
            _, documents = parse_filing_index(page)
            exhibits = [url for url, kind in documents if kind.startswith("EX-99")]
            for url in exhibits[:1]:
                try:
                    counts += tickers_in_press_release(self.client.fetch(url).text, EXCHANGE_TAG)
                except Exception as error:  # an unreadable exhibit only narrows the search
                    log.warning("tickers.exhibit_failed", url=url, error=str(error))
            read += bool(exhibits)
            if read == MAX_PRESS_RELEASES_READ:
                break
        return counts.most_common(1)[0][0] if counts else None

    def profile(self, cik: str) -> CompanyProfile:
        """Return what EDGAR's submissions document says about a CIK today.

        Reads the document :meth:`lookup` already fetched, so it costs no request.

        Args:
            cik: CIK without leading zeros.

        Returns:
            The profile; empty if EDGAR has no submissions for the CIK.
        """
        tables = self._submission_tables(cik)
        return CompanyProfile.from_submissions(tables[0]) if tables else CompanyProfile()

    def lookup(
        self, cik: str, around: date, share_class: str | None = None
    ) -> tuple[str | None, str]:
        """Find the ticker a CIK traded under around a date.

        Args:
            cik: CIK without leading zeros.
            around: A date inside the company's time in the index.
            share_class: Class letter the fund report names ("B" for "Class B"), used to
                pick among several share classes; None if it names none.

        Returns:
            ``(ticker, how)`` where ``how`` is ``cover_page``, ``xbrl``, ``today``,
            ``press_release`` or ``none``.
        """
        tables = self._submission_tables(cik)
        tickers_today = [str(ticker) for ticker in tables[0].get("tickers", [])] if tables else []

        def closest(forms: frozenset[str], since: date = date.min) -> list[tuple[date, str]]:
            found = [filing for table in tables for filing in _filings_of(table, forms)]
            found = [filing for filing in found if filing[0] >= since]
            return sorted(found, key=lambda filing: abs((filing[0] - around).days))

        # Only the closest 10-K with XBRL is read: a later one may name a later symbol
        # (DowDuPont's 2017 symbol DWDP was DD on its 10-Ks from 2020).
        for _, accession in closest(ANNUAL_FORMS, XBRL_START)[:MAX_ANNUAL_REPORTS_PROBED]:
            page = self._index_page(cik, accession)
            if page is None:
                continue
            prefix = ticker_from_index_page(page)
            symbols = self._cover_page_symbols(cik, accession) if _HAS_XBRL.search(page) else []
            if symbols:
                symbol = choose_symbol(symbols, share_class, prefix, tickers_today)
                return spelled_as_today(symbol, tickers_today), "cover_page"
            if prefix:
                return spelled_as_today(prefix, tickers_today), "xbrl"
        if cik in self.ticker_today:
            return self.ticker_today[cik], "today"
        ticker = self._from_press_releases(cik, closest(PRESS_RELEASE_FORMS))
        if ticker:
            return ticker, "press_release"
        return None, "none"
