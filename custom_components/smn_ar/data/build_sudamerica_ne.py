"""One-off script that built sudamerica_ne.json — not run at runtime.

Natural Earth 1:50m (public domain) land, lakes and main rivers around
Argentina, clipped and simplified for the country avisos map's own
basemap (see basemap.py). Regenerate with shapely installed and the
GeoJSON from github.com/nvkelso/natural-earth-vector (geojson/
ne_50m_land, ne_50m_lakes, ne_50m_rivers_lake_centerlines) in SRC:

    python build_sudamerica_ne.py SRC sudamerica_ne.json
"""
import json, sys
from shapely.geometry import shape, box, mapping
src, out = sys.argv[1], sys.argv[2]
B = box(-82, -60, -42, -14)
def geoms(name):
    for f in json.load(open(f"{src}/{name}.geojson"))["features"]:
        g = shape(f["geometry"]).intersection(B)
        if not g.is_empty: yield f["properties"], g
def rings(g):
    polys = [g] if g.geom_type == "Polygon" else getattr(g, "geoms", [])
    for p in polys:
        if p.geom_type != "Polygon": continue
        p = p.simplify(0.02)
        if p.area < 0.01: continue
        yield [[round(x, 3), round(y, 3)] for x, y in p.exterior.coords]
def lines(g):
    ls = [g] if g.geom_type == "LineString" else getattr(g, "geoms", [])
    for l in ls:
        if l.geom_type != "LineString": continue
        l = l.simplify(0.02)
        yield [[round(x, 3), round(y, 3)] for x, y in l.coords]
land = [r for _, g in geoms("ne_50m_land") for r in rings(g)]
lakes = [r for _, g in geoms("ne_50m_lakes") for r in rings(g)]
rivers = [l for p, g in geoms("ne_50m_rivers_lake_centerlines") if (p.get("scalerank") or 9) <= 6 for l in lines(g)]
json.dump({"land": land, "lakes": lakes, "rivers": rivers}, open(out, "w"), separators=(",", ":"))
print(len(land), len(lakes), len(rivers))
