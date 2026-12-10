from nested import clone_grid


def test_clone_grid_is_deep():
    grid = [[1, 2], [3, 4]]
    clone = clone_grid(grid)
    clone[0][0] = 99
    assert grid[0][0] == 1
