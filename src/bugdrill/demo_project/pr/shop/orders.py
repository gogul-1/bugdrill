"""A tiny order service: the sample project bugdrill's demo runs on."""

from dataclasses import dataclass, field

MAX_DISCOUNT_PERCENT = 30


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
    discount: float = 0.0
    refunded: float = 0.0


def order_total(order: Order) -> float:
    return round(sum(price * qty for _, price, qty in order.items), 2)


def cancel(order: Order) -> Order:
    if order.status == "shipped":
        raise ValueError("shipped orders can't be cancelled")
    order.status = "cancelled"
    return order


def apply_discount(order: Order, user: User, percent: float) -> float:
    """Give a percentage discount. Only admins may do this, and never above the cap."""
    if not user.is_admin:
        raise PermissionDenied("only admins can give discounts")
    if percent <= 0 or percent > MAX_DISCOUNT_PERCENT:
        raise ValueError(f"discount must be between 0 and {MAX_DISCOUNT_PERCENT}%")
    order.discount = round(order_total(order) * percent / 100, 2)
    return order_total(order) - order.discount


def refund(order: Order, amount: float, audit_log) -> float:
    """Refund part of what the customer paid, and record it in the audit log."""
    paid = order_total(order) - order.discount
    if amount > paid - order.refunded:
        raise ValueError("refund is larger than what was paid")
    order.refunded += amount
    audit_log.record(order.id, amount)
    return order.refunded
