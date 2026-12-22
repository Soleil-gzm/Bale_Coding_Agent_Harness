def total(prices):
    return sum(prices)


def apply_discount(amount, percent):
    # TODO: clamp percent to the range 0..100 before applying it
    return amount * (100 - percent) / 100
