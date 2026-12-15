def leaf(x):
    return (x * 17 + 11) & 65535


def loop(count):
    value = 0
    for _ in range(count):
        value = leaf(value)
    return value
