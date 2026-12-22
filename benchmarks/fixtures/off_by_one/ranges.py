def sum_range(start, end):
    """Return the sum of integers from start to end, both inclusive."""
    total = 0
    for value in range(start, end):
        total += value
    return total
