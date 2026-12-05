"""
PW-24: read landmarks and places from an OpenStreetMap file (.osm.pbf or .osm).

The file for the whole country comes from Geofabrik:
https://download.geofabrik.de/asia/lebanon.html  ->  lebanon-latest.osm.pbf

We keep two kinds of objects:
    landmarks  anything with a name and a "landmark" tag (amenity, shop, tourism...)
    places     cities, towns, villages and neighbourhoods (place=*), used as areas

A shop can be mapped as a point (node) or as a building outline (area).
For an outline we keep one point inside it, so every landmark is a point.
"""
import re
from dataclasses import dataclass, field

import osmium
from django.contrib.gis.geos import GEOSException, GEOSGeometry

# Same tags as the PW-5 coverage study, in this order of priority for the category
LANDMARK_KEYS = ["amenity", "shop", "tourism", "historic", "leisure", "office", "healthcare"]

# Named, but nobody gives directions with them
SKIP_VALUES = {
    "amenity": {"parking", "parking_space", "parking_entrance", "bench", "waste_basket",
                "waste_disposal", "toilets", "vending_machine", "recycling", "shelter",
                "bicycle_parking", "motorcycle_parking", "drinking_water", "telephone"},
    "leisure": {"pitch", "playground", "garden", "swimming_pool", "track"},
}

PLACE_KINDS = {"city", "town", "village", "suburb", "quarter", "neighbourhood", "hamlet"}

ARABIC = re.compile(r"[؀-ۿ]")


def arabic_name(tags):
    """name:ar, or the main name when it is written in Arabic."""
    name_ar = tags.get("name:ar", "")
    name = tags.get("name", "")
    return name_ar or (name if ARABIC.search(name) else "")


def landmark_category(tags):
    """"amenity=pharmacy" for the first landmark key the object has, or None."""
    for key in LANDMARK_KEYS:
        value = tags.get(key)
        if value and value not in SKIP_VALUES.get(key, ()):
            return f"{key}={value}"
    return None


@dataclass
class OsmData:
    landmarks: list = field(default_factory=list)  # dicts ready for Landmark(...)
    places: list = field(default_factory=list)     # dicts ready for Place(...)
    broken_areas: int = 0                          # outlines OSM could not close


class _Handler(osmium.SimpleHandler):
    def __init__(self):
        super().__init__()
        self.data = OsmData()
        self.wkb = osmium.geom.WKBFactory()

    def _keep(self, osm_id, tags, lon, lat):
        name = tags.get("name", "").strip()
        if not name:
            return
        place = tags.get("place")
        if place in PLACE_KINDS:
            self.data.places.append({
                "osm_id": osm_id, "name": name, "name_ar": arabic_name(tags),
                "name_en": tags.get("name:en", ""), "kind": place, "lon": lon, "lat": lat,
            })
            return
        category = landmark_category(tags)
        if category:
            self.data.landmarks.append({
                "osm_id": osm_id, "name": name, "name_ar": arabic_name(tags),
                "name_en": tags.get("name:en", ""), "alt_name": tags.get("alt_name", ""),
                "brand": tags.get("brand", ""), "category": category, "lon": lon, "lat": lat,
            })

    def node(self, n):
        if "name" in n.tags:  # quick check before copying the tags
            self._keep(f"n{n.id}", dict(n.tags), n.location.lon, n.location.lat)

    def area(self, a):
        if "name" not in a.tags:
            return
        tags = dict(a.tags)
        if not (tags.get("place") in PLACE_KINDS or landmark_category(tags)):
            return
        try:
            point = GEOSGeometry(self.wkb.create_multipolygon(a)).point_on_surface
        except (osmium.InvalidLocationError, RuntimeError, ValueError, GEOSException):  # broken outline: skip
            self.data.broken_areas += 1
            return
        self._keep(f"a{a.id}", tags, point.x, point.y)


def read_osm(path):
    """Read an .osm.pbf (or .osm) file and return its landmarks and places."""
    handler = _Handler()
    # locations=True keeps node positions in memory, needed to build the outlines of areas
    handler.apply_file(str(path), locations=True)
    return handler.data
