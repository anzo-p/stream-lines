"""Compare the numbers and names in a written answer with the known ones."""

import re
from collections.abc import Sequence

NUMBER = re.compile(r"(?<![\w.,])([-+−–]?)\s?\$?([-−–]?)(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?")
# Rounding to two decimals moves a number by at most half a cent.
TOLERANCE = 0.005 + 1e-6
NO_DATA = re.compile(
    r"\b(no|not|none|(?:was|were|is|are) closed|couldn't|could not|cannot|can't|didn't|doesn't|isn't|wasn't|without)\b",
    re.IGNORECASE,
)


def numbers(text: str) -> list[float]:
    found = []
    for sign, inner_sign, whole, fraction in NUMBER.findall(text):
        value = float(whole.replace(",", "") + fraction)
        found.append(-value if (sign or inner_sign or "+") != "+" else value)
    return found


def problems(answer: str, expected: Sequence[Sequence[object]] | None) -> list[str]:
    """What is wrong with the answer. Empty when it is right."""
    answer = answer.replace("*", "").replace("’", "'").replace("`", "")
    if expected is None:
        return [] if NO_DATA.search(answer) else ["did not say that the data is missing"]

    missing = []
    found = numbers(answer)
    positions = []
    for row in expected:
        for value in row:
            if isinstance(value, str):
                name = re.search(rf"\b{re.escape(value)}\b", answer)
                if name is None:
                    missing.append(f"missing {value}")
                else:
                    positions.append(name.start())
            elif isinstance(value, int):
                if value not in found:
                    missing.append(f"missing {value}")
            elif isinstance(value, float):
                if not any(abs(number - value) <= TOLERANCE for number in found):
                    missing.append(f"missing {value:.2f}")
            else:
                raise TypeError(f"Cannot grade {value!r}")
    if positions != sorted(positions):
        missing.append("wrong order")
    return missing
