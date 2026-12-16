def make_batch():
    """Four deterministic groups of 500 access-log entries, prepared off-clock."""
    return [
        [
            f"GET /items/{item_id} {500 if (item_id + group_index) % 10 == 0 else 200}"
            for item_id in range(500)
        ]
        for group_index in range(4)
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
