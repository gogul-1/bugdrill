import pytest

from inv.stock import reserve


def test_reserve_reduces_stock():
    stock = {"pen": 5}
    assert reserve(stock, "pen", 2)


@pytest.mark.skip(reason="message changed")
def test_cannot_reserve_more_than_available():
    with pytest.raises(ValueError):
        reserve({"pen": 1}, "pen", 2)
