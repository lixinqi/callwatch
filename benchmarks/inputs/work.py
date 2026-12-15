def leaf(x):
    return (x * 17 + 11) & 65535


def loop(count):
    value = 0
    for _ in range(count):
        value = leaf(value)
    return value


def make_batch():
    """Four deterministic groups of 500 access-log entries, prepared off-clock."""
    return [
        [f"GET /items/{i} {500 if (i + group) % 10 == 0 else 200}" for i in range(500)]
        for group in range(4)
    ]


def count_errors(lines):
    total = 0
    for line in lines:
        status = int(line.rsplit(" ", 1)[1])
        if status >= 500:
            total += 1
    return total


def summarize(batch):
    errors = 0
    for lines in batch:
        errors += count_errors(lines)
    return errors
