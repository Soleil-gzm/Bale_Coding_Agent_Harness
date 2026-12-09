"""String truncation helper."""


def truncate(text: str, limit: int) -> str:
    # 非正上限保持原文，不做截断
    if limit <= 0:
        return text
    return text[:limit]
