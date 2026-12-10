from collector import collect


def test_collect_is_independent_between_calls():
    assert collect("a") == ["a"]
    assert collect("b") == ["b"]
