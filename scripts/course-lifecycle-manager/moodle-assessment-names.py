"""Names for previous-year papers derived from their source categories."""

import re


def previous_year_name(category):
    parts = category.split("/")
    if len(parts) < 4 or parts[0] != "previous-year-question-bank":
        raise ValueError("Invalid previous-year category")
    match = re.fullmatch(r"([0-9]{4})(?:-(pi|pii))?", parts[2])
    if not match:
        raise ValueError("Previous-year category must identify a year and supported phase")
    year, phase = match.groups()
    return year if phase is None else f"{year} - Phase {'I' if phase == 'pi' else 'II'}"
