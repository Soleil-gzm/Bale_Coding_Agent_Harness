from . import pricing


def daily_report(orders):
    return sum(pricing.calc_total(order) for order in orders)
