"""Historic GICS sector membership, read from the SEC holdings reports of sector index funds.

Public API::

    from historic_sector_membership import get_sector_membership, list_sectors

    membership = get_sector_membership("information_technology", "2010-06-15")
    membership.to_csv("output/it_2010-06-15.csv")

Builds on the ``historic_index_membership`` package (EDGAR client, filing lists, holdings
parser), which it imports without changing.
"""

from historic_sector_membership.membership import (
    SectorMembership,
    get_sector_membership,
    list_sectors,
    load_sector_funds,
)

__all__ = ["SectorMembership", "get_sector_membership", "list_sectors", "load_sector_funds"]
