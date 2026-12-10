from strip_tags import strip_tags


def test_strip_tags_keeps_between_tags():
    assert strip_tags("<b>bold</b> and <i>italic</i>") == "bold and italic"
