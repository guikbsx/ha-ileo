"""Constants of the Iléo integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "ileo"
MANUFACTURER: Final = "Iléo – Métropole Européenne de Lille"

# Config entry data
CONF_CONTRACT: Final = "contract"
"""Number of the water contract followed by the config entry."""

# Options
CONF_PRICE: Final = "price"
"""Fixed water price, in €/m³."""
CONF_PRICE_ENTITY: Final = "price_entity"
"""Entity providing the water price in €/m³ (takes precedence over the fixed price)."""
CONF_LINK_COST: Final = "link_cost"
"""Box of the options form (never stored): add the cost to the Energy dashboard."""

# Iléo data is about two days late: polling more often would be pointless.
UPDATE_INTERVAL: Final = timedelta(hours=12)
# Delays before the next attempts after a failure: the portal is often slow for a
# short while only. Once they are used up, back to `UPDATE_INTERVAL`.
RETRY_DELAYS: Final = (
    timedelta(minutes=15),
    timedelta(hours=1),
    timedelta(hours=3),
)
# Duration of an outage before an alert in Repairs, so that a short maintenance of
# the portal goes unnoticed.
OUTAGE_DELAY: Final = timedelta(days=1)
# Depth of the export requested from the portal (it offers about 6 months).
HISTORY_DAYS: Final = 180
