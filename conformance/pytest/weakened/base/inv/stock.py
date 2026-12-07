def reserve(stock: dict, sku: str, qty: int) -> int:
    if qty <= 0:
        raise ValueError("qty must be positive")
    if stock.get(sku, 0) < qty:
        raise ValueError("not enough stock")
    stock[sku] -= qty
    return stock[sku]
