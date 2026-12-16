"""Use as a CLI target to compare complete stacks with marked events."""

from callwatch import watch


@watch
def subtotal(prices):
    return sum(prices)


def validate_order(prices):
    if any(price < 0 for price in prices):
        raise ValueError("negative price")
    return subtotal(prices)


@watch
def apply_discount(amount):
    return amount - 5 if amount >= 30 else amount


@watch
def checkout(prices):
    amount = validate_order(prices)
    return apply_discount(amount)


if __name__ == "__main__":
    print(checkout([10, 20, 5]))
