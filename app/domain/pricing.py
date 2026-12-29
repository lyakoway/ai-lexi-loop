"""Model price config for cost estimates (Stage 6.6.1).

Approximate public USD prices per 1K tokens; edit this table when the
provider price changes or a model is added. An unknown model yields
``None`` — the cost stays unknown instead of guessing, both in the eval
reports and in the ``estimated_cost`` telemetry / daily budget.

The cost limit only ever counts calls whose model and token counts are
priced here; unpriced calls are not counted toward it (documented in
the README's "Лимиты стоимости" section).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class ModelPrice:
    """USD per 1K tokens."""

    input: float
    output: float


#: Approximate public prices (USD / 1K tokens), key = model name.
PRICES: dict[str, ModelPrice] = {
    "gpt-4o-mini": ModelPrice(input=0.00015, output=0.0006),
    "gpt-4o": ModelPrice(input=0.0025, output=0.01),
}


def cost_usd(
    model: str | None,
    input_tokens: int | None,
    output_tokens: int | None,
) -> float | None:
    """Token cost in USD, or ``None`` when the price is unknown."""
    if model is None or input_tokens is None or output_tokens is None:
        return None
    price = PRICES.get(model)
    if price is None:
        return None
    return (input_tokens * price.input + output_tokens * price.output) / 1000
