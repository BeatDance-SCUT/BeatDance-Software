"""Numeric validation shared by recorded data and event evaluation."""

import math


def number(value, name):
    if isinstance(value, bool):
        raise ValueError(f"{name}: boolean is not a number")
    result = float(value)
    if not math.isfinite(result):
        raise ValueError(f"{name}: expected finite number")
    return result


def integer(value, name):
    result = number(value, name)
    if result < 0 or not result.is_integer():
        raise ValueError(f"{name}: expected nonnegative integer")
    return int(result)
