from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.mg_internal_dispatch_plan.tests import test_plan


@tagged('post_install', '-at_install')
class TestInternalTripLoad(test_plan.TestInternalDispatchPlan):

    def test_import_uses_native_lines_once_keeps_trip_and_inventory_unchanged(self):
        trip, _destination = self._make_internal_draft(packaged=True)
        env = self.env
        order = trip.mg_internal_trip_order_id
        out = order.mg_internal_loading_id
        inbound = order.mg_internal_receiving_id
        Load = trip.env['mg.transport.load']
        tracked = ('stock.picking', 'stock.move', 'stock.move.line', 'account.move', 'purchase.order',
                   'mg.road.trip.authorization', 'mg.road.trip.fare')
        counts = {model: env[model].search_count([]) for model in tracked}
        vals = {'trip_id': trip.id, 'order_line_id': order.line_ids.id, 'quantity': 35}
        with self.assertRaises(ValidationError), self.cr.savepoint():
            Load.create(vals.copy())
        with self.assertRaises(AccessError), self.cr.savepoint():
            Load.with_context(default_mg_loading_move_line_id=out.move_line_ids.id).create(vals.copy())
        self.assertFalse(trip.load_ids)
        result = trip.action_mg_import_internal_loads()
        load = trip.load_ids
        self.assertEqual(result['res_id'], trip.id)
        self.assertEqual(trip.action_mg_import_internal_loads()['res_id'], trip.id)
        self.assertEqual(trip.load_ids, load)
        self.assertEqual(load.mg_loading_move_line_id, out.move_line_ids)
        self.assertEqual(load.mg_loading_uom_id, env.ref('uom.product_uom_ton'))
        self.assertEqual(load.quantity, 35)
        self.assertEqual(trip.payload_kg, 35000)
        self.assertEqual(load.mg_loading_plan_stop_id.kind, 'load')
        self.assertEqual(load.mg_receiving_plan_stop_id.kind, 'unload')
        self.assertEqual(load.mg_loading_plan_stop_id.plan_id, trip.mg_dispatch_plan_id)
        self.assertEqual(load.mg_receiving_plan_stop_id.plan_id, trip.mg_dispatch_plan_id)
        with self.assertRaises(AccessError), self.cr.savepoint():
            load.write({'quantity': 34})
        with self.assertRaises(AccessError), self.cr.savepoint():
            load.unlink()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trip.action_assign()
        self.assertEqual(trip.state, 'draft')
        self.assertFalse(trip.actual_start)
        self.assertEqual(out.state, 'done')
        self.assertNotEqual(inbound.state, 'done')
        self.assertEqual({model: env[model].search_count([]) for model in tracked}, counts)
        locations = [out.location_id, out.location_dest_id, inbound.location_dest_id]
        self.assertEqual([
            sum(env['stock.quant'].search([('product_id', '=', load.mg_loading_product_id.id),
                ('location_id', '=', loc.id)]).mapped('quantity')) for loc in locations], [63, 35, 0])
        denied = new_test_user(env, login='internal_no_cargo_inventory',
                                 groups='mg_land_transport.group_transport_manager')
        self.assertFalse(Load.with_user(denied).search([('id', '=', load.id)]))
        with self.assertRaises(AccessError):
            trip.with_user(denied).action_mg_import_internal_loads()

        addresses = env['mg.location'].create([
            {'name': code, 'code': code, 'kind': 'warehouse', 'country_id': env.ref('base.ye').id}
            for code in ('LOAD-LEGACY-O', 'LOAD-LEGACY-D')])
        route = env['mg.transport.route'].create({'name': 'Unrelated legacy route', 'company_id': trip.company_id.id,
            'origin_id': addresses[0].id, 'destination_id': addresses[1].id, 'distance_km': 5})
        legacy = trip.env['mg.transport.trip'].create({'route_id': route.id, 'company_id': trip.company_id.id,
            'vehicle_id': trip.vehicle_id.id, 'driver_id': trip.driver_id.id,
            'planned_start': fields.Datetime.now(), 'planned_end': trip.planned_end})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            Load.create(dict(vals, trip_id=legacy.id))
        self.assertFalse(legacy.load_ids)
