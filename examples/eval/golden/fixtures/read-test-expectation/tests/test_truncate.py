from truncate import truncate


def test_truncate_zero_limit_keeps_text():
    assert truncate("abcdef", 0) == "abcdef"


def test_truncate_short_text_is_unchanged():
    assert truncate("ab", 5) == "ab"
