from math import isclose

from odoo.addons.mg_road_map_route.models.maps import (
    DIRECTIONS_URL, RoutingError, _geocode, _json, _point, _positive,
)


def build_group_route(stops, key):
    """Use one ordered route request, not the sum of warehouse-customer orders."""
    if not 2 <= len(stops) <= 50:
        raise RoutingError('invalid_stops')
    unique = {}
    points = []
    for stop in stops:
        if stop not in unique:
            unique[stop] = _geocode(*stop, key)
        points.append(unique[stop])
    if any(a == b for a, b in zip(points, points[1:])):
        raise RoutingError('ambiguous')
    features = _json('POST', DIRECTIONS_URL, key, json={
        'coordinates': points, 'instructions': False,
        'units': 'm', 'radiuses': [100] * len(points),
    })
    if len(features) != 1:
        raise RoutingError('no_road')
    try:
        feature = features[0]
        geometry = feature['geometry']
        properties = feature['properties']
        segments = properties['segments']
        coordinates = geometry['coordinates']
        if (not isinstance(segments, list) or len(segments) != len(points) - 1
                or geometry['type'] != 'LineString' or not isinstance(coordinates, list)
                or not 2 <= len(coordinates) <= 20_000):
            raise RoutingError('provider')
        distance = _positive(properties['summary']['distance'])
        duration = _positive(properties['summary']['duration'])
        if not isclose(sum(_positive(item['distance']) for item in segments), distance, abs_tol=1.0):
            raise RoutingError('provider')
        return distance, duration, [_point(point) for point in coordinates]
    except (TypeError, KeyError, AttributeError):
        raise RoutingError('provider') from None
