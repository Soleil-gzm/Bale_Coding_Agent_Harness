"""Discount rules."""

CAP = 40


def apply_discount(amount: int, percent: int) -> int:
    # 折扣金额有上限，避免大额订单被减成负数
    return amount - min(amount * percent // 100, CAP)
