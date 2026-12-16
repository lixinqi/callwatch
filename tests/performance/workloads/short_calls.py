def leaf(value):
    return (value * 17 + 11) & 65535


def loop(call_count):
    value = 0
    for _ in range(call_count):
        value = leaf(value)
    return value
