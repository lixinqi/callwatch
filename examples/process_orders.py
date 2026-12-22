"""Run with the CLI to see how an order reaches each function."""


def subtotal(prices):
    return sum(prices)


def validate_order(prices):
    if any(price < 0 for price in prices):
        raise ValueError("negative price")
    return subtotal(prices)


def apply_discount(amount):
    return amount - 5 if amount >= 30 else amount


def checkout(prices):
    amount = validate_order(prices)
    return apply_discount(amount)


if __name__ == "__main__":
    print(checkout([10, 20, 5]))
