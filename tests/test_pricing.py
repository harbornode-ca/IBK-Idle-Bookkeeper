import pytest

from ibk.services.pricing import cost_for, format_cost, format_prices


def test_cost_is_tokens_times_price_per_million():
    assert cost_for(1_000_000, 0, 3.0, 15.0) == pytest.approx(3.0)
    assert cost_for(0, 1_000_000, 3.0, 15.0) == pytest.approx(15.0)
    assert cost_for(2000, 500, 3.0, 15.0) == pytest.approx(0.006 + 0.0075)


def test_no_prices_means_no_cost():
    assert cost_for(5000, 5000, 0.0, 0.0) == 0.0


def test_format_cost_two_decimals_and_small_amounts():
    assert format_cost(0.07) == "$0.07"
    assert format_cost(1.5) == "$1.50"
    assert format_cost(0) == "$0.00"
    assert format_cost(0.0042) == "$0.0042"


def test_format_prices_for_startup_log():
    assert format_prices(3, 15) == "$3.00 per 1M input tokens, $15.00 per 1M output tokens"
