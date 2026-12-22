def to_cents(amount):
    return int(amount * 100)


def format_amount(cents):
    return f"{cents // 100}.{cents % 100:02d}"
