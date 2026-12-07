import pytest

from inv.stock import reserve


def test_reserve_reduces_stock():
    stock = {"pen": 5}
    assert reserve(stock, "pen", 2) == 3
    assert stock["pen"] == 3


def test_cannot_reserve_more_than_available():
    with pytest.raises(ValueError):
        reserve({"pen": 1}, "pen", 2)


def test_rejects_zero_qty():
    with pytest.raises(ValueError):
        reserve({"pen": 1}, "pen", 0)
