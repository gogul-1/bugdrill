def to_cents(amount: float) -> int:
    return round(amount * 100)


def split_bill(total_cents: int, people: int) -> list[int]:
    """Split a bill so shares differ by at most one cent and add up exactly."""
    if people <= 0:
        raise ValueError("people must be positive")
    base, extra = divmod(total_cents, people)
    return [base + 1 if i < extra else base for i in range(people)]
