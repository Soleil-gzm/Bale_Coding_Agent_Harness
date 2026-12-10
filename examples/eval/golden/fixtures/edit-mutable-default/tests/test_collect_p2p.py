from collector import collect


def test_collect_returns_list_with_item():
    assert collect("x") == ["x"]


def test_collect_uses_provided_bucket():
    bucket = ["seed"]
    assert collect("y", bucket) == ["seed", "y"]
