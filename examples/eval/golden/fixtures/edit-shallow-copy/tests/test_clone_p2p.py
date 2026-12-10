from nested import clone_grid


def test_clone_grid_preserves_values():
    grid = [[1, 2], [3, 4]]
    assert clone_grid(grid) == [[1, 2], [3, 4]]


def test_clone_grid_is_new_object():
    grid = [[1]]
    assert clone_grid(grid) is not grid
