import os
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, tagged

from odoo.addons.mg_sale_address_transport.tests import test_predeparture_native

from ..models import maps


@tagged('post_install', '-at_install')
class TestRoadMapNative(test_predeparture_native.TestNativeLoadBeforeDelivery):

    def test_actual_loading_addresses_measure_without_route_catalog_or_invoice(self):
        self.env.company.mg_road_map_enabled = True
        super().test_two_internal_load_batches_leave_customer_delivery_unvalidated()

    def _assert_readiness_without_reservation(self, quote, manager, ship_to, country):
        records = quote.order_ids.sorted('id')
        self.assertEqual(len(records), 2)
        self.assertFalse(records.route_id)
        with self.assertRaisesRegex(UserError, 'لا تُستخدم المسارات المعرّفة مسبقًا'), self.cr.savepoint():
            self.env['mg.transport.order'].with_user(manager).create({
                'company_id': records.company_id.id, 'partner_id': ship_to.id,
            })
        self.assertTrue(all(records.mapped('mg_map_queue_eligible')))
        with self.assertRaises(AccessError), self.cr.savepoint():
            records.write({'mg_map_distance_km': 12})
        with self.assertRaisesRegex(maps.RoutingError, 'restricted'):
            records[0]._mg_map_address_pair()
        sites = (records.mg_loading_warehouse_id.partner_id | records.mg_ship_to_id)
        sites.sudo().write({'mg_road_map_export_ok': True})
        cron = self.env['mg.transport.order']._cron_mg_calculate_map_routes
        with patch.dict(os.environ, {'MG_ORS_API_KEY': 'synthetic-key'}), patch(
                'odoo.addons.mg_road_map_route.models.route.route_by_addresses',
                side_effect=[(183456, 7200, [[42.9, 14.7], [44.4, 14.6]]), maps.RoutingError('no_road')]) as provider:
            cron()
            cron()
            cron()
            self.assertEqual(provider.call_count, 2)
            origin, delivery, _ = provider.call_args_list[0].args
            self.assertIn('TEST Hodeidah loading gate', origin[0])
            self.assertIn('TEST Dhamar receiving gate', delivery[0])
            self.assertEqual((origin[1], delivery[1]), ('YE', 'YE'))
        self.assertEqual(records[0].mg_map_state, 'ready')
        self.assertAlmostEqual(records[0].mg_map_distance_km, 183.456, places=3)
        self.assertEqual(records[0].mg_map_duration_minutes, 120)
        self.assertEqual(records[1].mg_map_state, 'no_road')
        self.assertEqual(records[1].mg_map_distance_km, 0)
        self.assertFalse(records[1].mg_map_calculated_at)
        self.assertEqual(quote.amount, 125)
        self.assertFalse(records.invoice_id)
        self.assertFalse(records.route_id)


@tagged('post_install', '-at_install')
class TestMapAdapter(TransactionCase):

    def _feature(self, point, country='YEM', confidence=0.94):
        return {'geometry': {'coordinates': point},
                'properties': {'layer': 'address', 'country_a': country, 'confidence': confidence}}

    def test_adapted_truck_geojson_uses_meter_distance(self):
        a, b = [42.9, 14.7], [44.4, 14.6]
        payload = {'geometry': {'type': 'LineString', 'coordinates': [a, b]},
                   'properties': {'summary': {'distance': 186755.5, 'duration': 9200}}}
        with patch.object(maps, '_json', side_effect=[
            [self._feature(a)], [self._feature(b)], [payload],
        ]) as calls:
            self.assertEqual(maps.route_by_addresses(('warehouse', 'YE'), ('customer', 'YE'), 'synthetic'),
                             (186755.5, 9200, [a, b]))
            self.assertEqual(calls.call_args.args[1], maps.DIRECTIONS_URL)
            self.assertEqual(calls.call_args.kwargs['json']['coordinates'], [a, b])
            self.assertIn('driving-hgv', maps.DIRECTIONS_URL)

    def test_ambiguous_or_wrong_country_never_falls_back_to_air_distance(self):
        a, b = [42.9, 14.7], [44.4, 14.6]
        for response in (
            [self._feature(a), self._feature(b)],
            [self._feature(a, country='MYS')],
            [self._feature(a, confidence=0.4)],
        ):
            with patch.object(maps, '_json', return_value=response) as calls:
                with self.assertRaisesRegex(maps.RoutingError, 'ambiguous'):
                    maps.route_by_addresses(('warehouse', 'YE'), ('customer', 'YE'), 'synthetic')
                self.assertEqual(calls.call_count, 1)
