from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestInternalDispatchPlan(TransactionCase):

    def test_internal_plan_and_draft_without_fare_or_financial_side_effects(self):
        self._make_internal_draft()

    def _make_internal_draft(self, packaged=False, route_response=None):
        e = self.env
        company = e.company
        groups = 'mg_land_transport.group_transport_manager,stock.group_stock_manager,fleet.fleet_group_user'
        user = new_test_user(e, login='synthetic_internal_dispatch', groups=groups)
        incomplete = new_test_user(e, login='synthetic_internal_dispatch_no_inventory',
                                   groups='mg_land_transport.group_transport_manager')
        country = e.ref('base.ye')
        site_a, site_b = e['res.partner'].create([
            {'name': name, 'street': street, 'country_id': country.id}
            for name, street in (('Synthetic Port', 'Test loading street'), ('Synthetic Inland', 'Test receiving street'))
        ])
        a, b = e['stock.warehouse'].create([
            {'name': site.name, 'code': code, 'company_id': company.id, 'partner_id': site.id}
            for site, code in ((site_a, 'SYPA'), (site_b, 'SYIB'))
        ])
        transit = e['stock.location'].create({'name': 'Synthetic owned transit', 'usage': 'transit',
                                              'company_id': company.id})
        tonne = e.ref('uom.product_uom_ton')
        p = e['product.product'].create({'name': 'Synthetic steel', 'uom_id': tonne.id, 'is_storable': True})
        if packaged:
            package = e['stock.package'].create({'name': 'SYNTH-INTACT-BOX'})
            e['stock.quant']._update_available_quantity(p, a.lot_stock_id, 35, package_id=package)
            e['stock.quant']._update_available_quantity(p, a.lot_stock_id, 63)
        else:
            e['stock.quant']._update_available_quantity(p, a.lot_stock_id, 98)

        def transfer(warehouse, src, dest, origin=False):
            values = {'product_id': p.id, 'product_uom': tonne.id, 'product_uom_qty': 35,
                      'location_id': src.id, 'location_dest_id': dest.id}
            if origin:
                values |= {'move_orig_ids': [Command.link(origin.id)], 'procure_method': 'make_to_order'}
            result = e['stock.picking'].create({
                'picking_type_id': warehouse.int_type_id.id, 'location_id': src.id, 'location_dest_id': dest.id,
                'move_ids': [Command.create(values)],
            })
            result.action_confirm()
            return result

        def finish(picking):
            picking.action_assign()
            picking.move_ids.quantity = 35
            if packaged:
                line = picking.move_line_ids
                line.ensure_one()
                line.write({'package_id': package.id, 'result_package_id': package.id})
            picking.move_ids.picked = True
            picking.with_context(skip_backorder=True).button_validate()
            self.assertEqual(picking.state, 'done')

        def on_hand(loc):
            return sum(e['stock.quant'].search([('product_id', '=', p.id), ('location_id', '=', loc.id)]).mapped('quantity'))

        loading = transfer(a, a.lot_stock_id, transit)
        inbound = transfer(b, transit, b.lot_stock_id, loading.move_ids)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            loading.with_user(user).action_mg_open_internal_transport()
        finish(loading)
        self.assertEqual((on_hand(a.lot_stock_id), on_hand(transit), on_hand(b.lot_stock_id)), (63, 35, 0))
        with self.assertRaises(AccessError):
            loading.with_user(incomplete).action_mg_open_internal_transport()
        records = ('stock.move', 'stock.picking', 'sale.order', 'account.move', 'mg.road.trip.fare', 'mg.road.trip.authorization', 'mg.transport.route')
        counts = {name: e[name].search_count([]) for name in records}
        order = e['mg.transport.order'].with_user(user).browse(loading.with_user(user).action_mg_open_internal_transport()['res_id'])
        self.assertEqual(order.id, loading.with_user(user).action_mg_open_internal_transport()['res_id'])
        self.assertEqual(order.state, 'draft')
        self.assertFalse(order.invoice_id or order.mg_sale_order_id or order.mg_loading_sale_id or order.route_id)
        self.assertEqual(order.mg_internal_receiving_id, inbound)
        self.assertEqual(order.mg_internal_origin_address, site_a.contact_address)
        self.assertEqual(order.mg_internal_destination_address, site_b.contact_address)
        self.assertEqual(order.line_ids.mg_internal_move_line_id, loading.move_line_ids)
        self.assertEqual(order.line_ids.quantity, 35)
        self.assertEqual(order.line_ids.unit_weight_kg * order.line_ids.quantity, 35000)
        self.assertEqual(order.line_ids.mg_internal_mass_state, 'verified')
        self.assertEqual({name: e[name].search_count([]) for name in records}, counts)
        with self.assertRaises(AccessError):
            order.write({'invoice_id': False})
        with self.assertRaises(UserError), self.cr.savepoint():
            order.action_submit()
        self.assertFalse(e['mg.transport.order'].with_user(incomplete).search([('id', '=', order.id)]))

        plans = e['mg.road.dispatch.plan'].with_user(user)
        plan = plans.browse(order.action_mg_open_internal_plan()['res_id'])
        self.assertEqual(plan.id, order.action_mg_open_internal_plan()['res_id'])
        self.assertEqual(plan.company_id, company)
        self.assertFalse(plan.authorization_id)
        self.assertEqual(plan.stop_ids.mapped('kind'), ['load', 'unload'])
        self.assertEqual(plan.stop_ids.partner_id, site_a | site_b)
        self.assertEqual(plan.payload_kg, 35000)
        self.assertFalse(plans.with_user(incomplete).search([('id', '=', plan.id)]))
        self.assertTrue(set(plan.action_open_pickings()['domain'][0][2]) == {loading.id,inbound.id})
        brand = e['fleet.vehicle.model.brand'].create({'name': 'Internal test brand'})
        model = e['fleet.vehicle.model'].create({'name': 'Internal test vehicle', 'brand_id': brand.id})
        vehicle = e['fleet.vehicle'].create({'model_id': model.id, 'company_id':company.id})
        driver = e['mg.transport.driver'].create({'company_id': company.id,
            'partner_id': e['res.partner'].create({'name': 'Internal test driver'}).id,
            'license_number': 'INTERNAL-TEST', 'license_expiry': fields.Date.today() + timedelta(days=60)})
        start = fields.Datetime.now()
        wizard = e['mg.address.trip.draft.wizard'].with_user(user).create({
            'company_id': company.id, 'plan_id': plan.id, 'vehicle_id': vehicle.id, 'driver_id': driver.id,
            'planned_start': start, 'planned_end': start + timedelta(hours=8),
        })
        with self.assertRaises(ValidationError), self.cr.savepoint():
            wizard.action_create_draft()
        with patch('odoo.addons.mg_road_dispatch_plan.models.dispatch_plan.build_group_route',
                   return_value=route_response or (160000, 10800, [[43,14],[44,15]])) as fake:
            plan.sudo()._mg_measure_route('synthetic-test')
            self.assertEqual(fake.call_count, 0)
            company.mg_internal_map_enabled = True  # Test flag only; the network adapter remains mocked.
            (site_a | site_b).write({'mg_road_map_export_ok': True})
            plan.sudo()._mg_measure_route('synthetic-test')
            self.assertEqual(fake.call_count, 1)
            self.assertEqual(len(fake.call_args.args[0]), 2)
        self.assertEqual(plan.distance_km, 160)
        self.assertEqual(plan.routing_state, 'ready')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            site_b.street = 'Changed synthetic receiving address'
            wizard.action_create_draft()
        trip = e['mg.transport.trip'].with_user(user).browse(wizard.action_create_draft()['res_id'])
        self.assertEqual(wizard.action_create_draft()['res_id'], trip.id)
        self.assertFalse(trip.route_id)
        self.assertEqual(trip.state, 'draft')
        self.assertEqual(trip.mg_plan_picking_ids, loading)
        self.assertEqual(trip.mg_plan_payload_kg, 35000)
        with self.assertRaises(ValidationError):
            trip.action_assign()
        self.assertEqual({name: e[name].search_count([]) for name in records}, counts)
        self.assertEqual((on_hand(a.lot_stock_id), on_hand(transit), on_hand(b.lot_stock_id)), (63, 35, 0))
        return trip, site_b
