"""Our own map: OSM's elements trimmed to what the Radar draws."""
from custom_components.smn_ar.basemap import _simplify, _stitch, parse_osm_elements


def _geometry(points):
    return [{"lat": lat, "lon": lon} for lon, lat in points]


def test_parse_keeps_roads_lakes_rivers() -> None:
    square = [(-64.5, -31.2), (-64.4, -31.2), (-64.4, -31.1), (-64.5, -31.1), (-64.5, -31.2)]
    tiny = [(-64.0, -31.0), (-64.0001, -31.0), (-64.0001, -31.0001), (-64.0, -31.0)]
    elements = [
        {"type": "way", "tags": {"highway": "motorway"}, "geometry": _geometry([(-64.2, -31.4), (-64.1, -31.4)])},
        {"type": "way", "tags": {"highway": "residential"}, "geometry": _geometry([(-64.2, -31.4), (-64.1, -31.4)])},
        {"type": "way", "tags": {"waterway": "river"}, "geometry": _geometry([(-64.3, -31.5), (-64.2, -31.6)])},
        {"type": "way", "tags": {"natural": "water"}, "geometry": _geometry(square)},
        {"type": "way", "tags": {"natural": "water"}, "geometry": _geometry(tiny)},
        {
            "type": "relation",
            "tags": {"natural": "water"},
            "members": [
                {"role": "outer", "geometry": _geometry(square[:3])},
                {"role": "outer", "geometry": _geometry(square[2:])},
            ],
        },
    ]
    features = parse_osm_elements(elements)
    assert [kind for kind, _ in features["roads"]] == ["motorway"]
    assert len(features["rivers"]) == 1
    # The square lake, as a way and as a relation's stitched ways; not the tiny one.
    assert len(features["water"]) == 2
    assert all(ring[0] == ring[-1] for ring in features["water"])


def test_simplify_drops_points_on_a_line() -> None:
    line = [[-64.0 + i * 0.001, -31.0] for i in range(100)]
    assert _simplify(line) == [line[0], line[-1]]
    bent = line[:50] + [[-63.95, -30.9]] + line[51:]
    assert [-63.95, -30.9] in _simplify(bent)


def test_stitch_reversed_segments() -> None:
    rings = _stitch([[[0, 0], [1, 0], [1, 1]], [[0, 0], [0, 1], [1, 1]]])
    assert len(rings) == 1 and rings[0][0] == rings[0][-1]
