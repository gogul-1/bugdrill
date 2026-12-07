import pytest

from shop.orders import Order, cancel, order_total


def make_order() -> Order:
    return Order(id=1, items=[("pen", 2.5, 4), ("book", 20.0, 1)])


def test_order_total():
    assert order_total(make_order()) == 30.0


def test_cancel_open_order():
    assert cancel(make_order()).status == "cancelled"


def test_cannot_cancel_shipped_order():
    order = make_order()
    order.status = "shipped"
    with pytest.raises(ValueError):
        cancel(order)
