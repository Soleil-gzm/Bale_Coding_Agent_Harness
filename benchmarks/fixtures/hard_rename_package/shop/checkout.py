from .pricing import calc_total


def checkout(cart, member=False):
    discount = 0.1 if member else 0
    return {"total": calc_total(cart, discount=discount), "member": member}
