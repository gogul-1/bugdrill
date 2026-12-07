def reserve(stock: dict, sku: str, qty: int) -> int:
    if qty <= 0:
        raise ValueError("qty must be positive")
    available = stock.get(sku, 0)
    if available < qty:
        raise ValueError(f"only {available} left")
    stock[sku] = available - qty
    return stock[sku]
