"""A tiny order service: the sample project bugdrill's demo runs on."""

from dataclasses import dataclass, field


class PermissionDenied(Exception):
    pass


@dataclass
class User:
    name: str
    is_admin: bool = False


@dataclass
class Order:
    id: int
    items: list[tuple[str, float, int]] = field(default_factory=list)  # (name, price, qty)
    status: str = "open"


def order_total(order: Order) -> float:
    return round(sum(price * qty for _, price, qty in order.items), 2)


def cancel(order: Order) -> Order:
    if order.status == "shipped":
        raise ValueError("shipped orders can't be cancelled")
    order.status = "cancelled"
    return order
