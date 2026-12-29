"""Model price config for the eval cost metric.

The table itself moved to :mod:`app.domain.pricing` (Stage 6.6.1) so the
budget layer and telemetry can use it without depending on the eval
package; this module re-exports it and keeps the existing eval imports
working unchanged.
"""

from app.domain.pricing import PRICES, ModelPrice, cost_usd

__all__ = ["PRICES", "ModelPrice", "cost_usd"]
