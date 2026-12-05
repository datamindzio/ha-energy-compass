"""Purchase-price eligibility for battery charging from the grid."""

from .models import Problem, Slot


def price_allows_grid_charge(problem: Problem, slot: Slot) -> bool:
    """Compare final tariff prices, allowing only floating-point rounding noise.

    A forced night balancing interval charges whatever the price is.
    """
    ceiling = problem.maximum_grid_charge_price
    return slot.forced_charge or ceiling is None or slot.buy_per_kwh <= ceiling + 1e-9


def grid_charge_open(problem: Problem, slot: Slot) -> bool:
    """Whether the plan may charge the battery from the grid in this interval."""
    return (
        problem.battery.allow_grid_charge or slot.forced_charge
    ) and price_allows_grid_charge(problem, slot)
