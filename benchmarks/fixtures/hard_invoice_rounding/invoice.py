from money import format_amount, to_cents


def line_total(unit_price, quantity, tax_rate):
    return to_cents(unit_price * quantity * (1 + tax_rate))


def invoice_total(lines):
    return format_amount(sum(line_total(*line) for line in lines))
