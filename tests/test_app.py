from m97.app import _keep_order


def test_keep_order_sorts_largest_first_from_scratch():
    assert _keep_order([], {"a": 0.6, "b": 107.0, "c": 3.4}) == ["b", "c", "a"]


def test_keep_order_holds_near_equal_parts_in_place():
    previous = ["gufo", "openwebui", "raven-mcp"]
    sizes = {"gufo": 107.0, "openwebui": 0.60, "raven-mcp": 0.62}
    assert _keep_order(previous, sizes) == previous, "a lead within the margin moves nothing"
    # The control: past the margin, the same two do trade places.
    assert _keep_order(previous, dict(sizes, **{"raven-mcp": 0.85})) == ["gufo", "raven-mcp", "openwebui"]


def test_keep_order_drops_parts_gone_and_places_new_ones_by_size():
    assert _keep_order(["a", "gone", "b"], {"a": 5.0, "b": 1.0, "new": 3.0}) == ["a", "new", "b"]
