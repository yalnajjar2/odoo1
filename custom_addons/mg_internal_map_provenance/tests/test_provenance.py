from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.addons.mg_internal_dispatch_plan.tests import test_plan
from odoo.addons.mg_road_dispatch_plan.models import group_route


@tagged('post_install', '-at_install')
class TestInternalMapProvenance(test_plan.TestInternalDispatchPlan):

    def _synthetic_adapter_result(self):
        points = [[43.0, 14.0], [44.0, 15.0]]
        feature = {'geometry': {'type': 'LineString', 'coordinates': points},
                   'properties': {'summary': {'distance': 160000, 'duration': 10800},
                                  'segments': [{'distance': 160000, 'duration': 10800}],
                                  'way_points': [0, 1],
                                  'warnings': [{'code': 99, 'message': 'SYNTHETIC FREE TEXT'}]}}
        stops = [('Synthetic origin', 'YE'), ('Synthetic destination', 'YE')]
        with patch.object(group_route, '_geocode', side_effect=points), patch.object(
                group_route, '_json', return_value=[feature]) as vendor:
            route = group_route.build_group_route(stops, 'synthetic-no-key')
            self.assertEqual(vendor.call_count, 1)
        bad = dict(feature['properties'], way_points=[1, 0])
        with patch.object(group_route, '_geocode', side_effect=points), patch.object(
                group_route, '_json', return_value=[dict(feature, properties=bad)]):
            with self.assertRaisesRegex(group_route.RoutingError, 'provider'):
                group_route.build_group_route(stops, 'synthetic-no-key')
        with patch.object(group_route, '_geocode', side_effect=[[42, 13], points[1]]), patch.object(
                group_route, '_json', return_value=[feature]):
            with self.assertRaisesRegex(group_route.RoutingError, 'ambiguous'):
                group_route.build_group_route(stops, 'synthetic-no-key')
        return route

    def test_adapter_keeps_numeric_provenance_separate_from_live_authorization(self):
        route = self._synthetic_adapter_result()
        trip, _ = self._make_internal_draft(route_response=route)
        plan = trip.mg_dispatch_plan_id
        model = trip.env['mg.internal.road.measurement']
        document = model.search([('plan_id', '=', plan.id)])
        self.assertEqual(document.origin, 'adapter')
        self.assertEqual(document.provider, 'openrouteservice')
        self.assertEqual(document.vehicle_profile, 'driving-hgv')
        self.assertEqual((document.distance_km, document.duration_minutes), (160, 180))
        self.assertTrue(document.has_warnings)
        with self.assertRaises(AccessError):
            document.read(['source_data'])
        group = self.env.ref('mg_internal_map_provenance.group_internal_map_auditor')
        trip.env.user.sudo().group_ids = [Command.link(group.id)]
        data = document.source_data
        self.assertEqual(data['requested'], data['snapped'])
        self.assertEqual(data['geometry'], route.geometry)
        self.assertEqual(data['stop_ids'], plan.stop_ids.sorted('sequence').ids)
        self.assertEqual(data['segments'], [[160000, 10800]])
        self.assertEqual(data['warning_codes'], [99])
        self.assertNotIn('SYNTHETIC FREE TEXT', str(data))
        self.assertNotIn('synthetic-no-key', str(data))
        for operation in (lambda: model.create({'origin': 'adapter'}), lambda: document.write({'origin': 'adapter'}),
                          document.unlink):
            with self.assertRaises(AccessError), self.cr.savepoint():
                operation()
        plan.sudo()._mg_measure_route('not-called')
        self.assertEqual(model.search_count([('plan_id', '=', plan.id)]), 1)
        self.assertFalse(trip.actual_start)

    def test_legacy_tuple_is_unattributed_and_never_fabricates_provider(self):
        trip, _ = self._make_internal_draft()
        documents = trip.env['mg.internal.road.measurement'].search([('plan_id', '=', trip.mg_dispatch_plan_id.id)])
        self.assertEqual(documents.origin, 'unattributed')
        self.assertFalse(documents.provider or documents.adapter_schema)
        self.assertNotIn('requested', documents.sudo().source_data)
