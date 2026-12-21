from dataclasses import dataclass
from math import asin, cos, isclose, radians, sin, sqrt

from odoo.addons.mg_road_map_route.models.maps import (
    DIRECTIONS_URL, RoutingError, _geocode, _json, _point, _positive,
)


@dataclass(frozen=True)
class OrderedRouteResult:
    distance: float
    duration: float
    geometry: list
    observation: dict

    def __iter__(self):
        # Preserve the existing plan adapter's three-value interface.
        return iter((self.distance, self.duration, self.geometry))


def _gap_m(a, b):
    lon1, lat1 = map(radians, a)
    lon2, lat2 = map(radians, b)
    x = sin((lat2 - lat1) / 2) ** 2 + cos(lat1) * cos(lat2) * sin((lon2 - lon1) / 2) ** 2
    return 12742000 * asin(sqrt(min(1.0, x)))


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
        shape = [_point(point) for point in coordinates]
        indices = properties.get('way_points')
        if indices is None:
            # Historical responses still work for planning, never for provenance.
            return distance, duration, shape
        if (not isinstance(indices, list) or len(indices) != len(points)
                or any(type(i) is not int for i in indices)
                or indices[0] != 0 or indices[-1] != len(shape) - 1
                or any(a >= b for a, b in zip(indices, indices[1:]))):
            raise RoutingError('provider')
        snapped = [shape[i] for i in indices]
        requested = [_point(point) for point in points]
        if any(_gap_m(a, b) > 110 for a, b in zip(requested, snapped)):
            raise RoutingError('ambiguous')
        leg_seconds = [_positive(item['duration']) for item in segments]
        if not isclose(sum(leg_seconds), duration, abs_tol=max(1.0, 0.1 * len(segments))):
            raise RoutingError('provider')
        warnings = properties.get('warnings', [])
        if not isinstance(warnings, list):
            raise RoutingError('provider')
        # Never persist the provider's free-form warning text or original request.
        warning_codes = [w.get('code') for w in warnings[:50] if isinstance(w, dict) and type(w.get('code')) is int]
        return OrderedRouteResult(distance, duration, shape, {
            'schema': 'ors-v2-geojson/1',
            'provider': 'openrouteservice',
            'profile': 'driving-hgv',
            'requested': requested,
            'snapped': snapped,
            'indices': indices,
            'segments': [[item['distance'], timing] for item, timing in zip(segments, leg_seconds)],
            'warnings_present': bool(warnings),
            'warning_codes': warning_codes,
        })
    except (TypeError, KeyError, AttributeError):
        raise RoutingError('provider') from None
