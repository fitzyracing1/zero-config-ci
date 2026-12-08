from sample_python import add


def test_add_deliberately_failing():
    assert add(2, 3) == 6
