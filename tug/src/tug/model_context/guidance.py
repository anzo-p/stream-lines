"""How much the instructions steer the model's choice of indicators."""

from enum import Enum


class Guidance(str, Enum):
    """GUIDED names the calculated measures, notes on market indicators and the examples that
    pick an indicator. EXPLORATORY leaves the choice of indicators to the model and names only
    the building blocks among the measures."""

    GUIDED = "guided"
    EXPLORATORY = "exploratory"
