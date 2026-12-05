"""Model price config for the cost metric.

Approximate public USD prices per 1K tokens; edit this table when the
provider price changes or a model is added. An unknown model yields
``None`` — the report says "price unknown" instead of guessing.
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
