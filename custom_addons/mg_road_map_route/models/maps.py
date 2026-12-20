import math

import requests


GEOCODE_URL = 'https://api.heigit.org/pelias/v1/search'
DIRECTIONS_URL = 'https://api.heigit.org/openrouteservice/v2/directions/driving-hgv/geojson'


class RoutingError(Exception):
    """Safe reason for a route the adapter cannot resolve."""


def _point(raw):
    if (not isinstance(raw, list) or len(raw) != 2
            or any(type(v) not in (int, float) or not math.isfinite(v) for v in raw)
            or not -180 <= raw[0] <= 180 or not -90 <= raw[1] <= 90):
        raise RoutingError('provider')
    return raw


def _positive(raw):
    if type(raw) not in (int, float) or not math.isfinite(raw) or raw <= 0:
        raise RoutingError('provider')
    return raw


def _json(method, url, key, **params):
    try:
        response = requests.request(
            method, url, headers={'Authorization': key, 'Accept': 'application/json'},
            timeout=(3, 6), allow_redirects=False, stream=True, **params,
        )
        with response:
            if response.status_code in (401, 403, 429):
                raise RoutingError('provider')
            if response.status_code == 404 and method == 'POST':
                raise RoutingError('no_road')
            if response.status_code != 200:
                raise RoutingError('provider')
            body = bytearray()
            for chunk in response.iter_content(chunk_size=8192):
                body.extend(chunk)
                if len(body) > 1_048_576:
                    raise RoutingError('provider')
            import json
            answer = json.loads(body)
    except (requests.RequestException, ValueError):
        # Provider exception messages may contain headers, identifiers or addresses.
        raise RoutingError('provider') from None
    if not isinstance(answer, dict) or not isinstance(answer.get('features'), list):
        raise RoutingError('provider')
    return answer['features']


def _geocode(address, country, key):
    candidates = _json('GET', GEOCODE_URL, key, params={
        'text': address, 'boundary.country': country, 'layers': 'address', 'size': 5,
    })
    points = []
    for row in candidates:
        try:
            props = row['properties']
            if (props.get('layer') == 'address'
                    and props.get('country_a') in (country, country3(country))
                    and type(props.get('confidence')) in (float, int)
                    and 0.85 <= props['confidence'] <= 1):
                points.append(_point(row['geometry']['coordinates']))
        except (TypeError, KeyError, AttributeError, RoutingError):
            continue
    if len({tuple(point) for point in points}) != 1:
        raise RoutingError('ambiguous')
    return points[0]


def country3(country):
    # ORM stores ISO2. openrouteservice may return ISO3 for country_a.
    import pycountry
    match = pycountry.countries.get(alpha_2=country)
    return match.alpha_3 if match else ''


def route_by_addresses(origin, destination, key):
    start = _geocode(*origin, key)
    end = _geocode(*destination, key)
    if start == end:
        raise RoutingError('ambiguous')
    features = _json('POST', DIRECTIONS_URL, key, json={
        'coordinates': [start, end], 'instructions': False, 'units': 'm', 'radiuses': [100, 100],
    })
    if len(features) != 1:
        raise RoutingError('no_road')
    try:
        feature = features[0]
        summary = feature['properties']['summary']
        geometry = feature['geometry']
        coordinates = geometry['coordinates']
        if geometry['type'] != 'LineString' or not isinstance(coordinates, list) or not 2 <= len(coordinates) <= 20_000:
            raise RoutingError('provider')
        return (_positive(summary['distance']), _positive(summary['duration']),
                [_point(point) for point in coordinates])
    except (KeyError, TypeError, AttributeError):
        raise RoutingError('provider') from None
