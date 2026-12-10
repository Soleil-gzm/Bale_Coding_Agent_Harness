from strip_tags import strip_tags


def test_strip_tags_removes_a_lone_tag():
    assert strip_tags("a<b>b") == "ab"


def test_strip_tags_keeps_plain_text():
    assert strip_tags("plain") == "plain"
