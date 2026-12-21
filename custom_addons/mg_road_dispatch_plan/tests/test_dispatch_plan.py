from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.mg_sale_address_transport.tests import test_predeparture_native

from ..models import group_route


@tagged('post_install', '-at_install')
class TestNativeDispatchPlan(test_predeparture_native.TestNativeLoadBeforeDelivery):

    def test_plan_links_sales_stock_and_approved_one_freight(self):
        super().test_two_internal_load_batches_leave_customer_delivery_unvalidated()

    def test_two_native_sales_two_delivery_addresses_three_group_stops(self):
        e = self.env
        groups = ('mg_land_transport.group_transport_manager,stock.group_stock_user,'
                  'account.group_account_readonly,sales_team.group_sale_salesman_all_leads')
        manager = new_test_user(e, login='group_plan_manager', groups=groups)
        approver = new_test_user(e, login='group_plan_approver', groups=groups)
        e.company.write({'mg_address_transport_enabled': True, 'mg_predeparture_loading': True})
        warehouse = e['stock.warehouse'].search([('company_id', '=', e.company.id)], limit=1)
        warehouse.delivery_steps = 'pick_pack_ship'
        country = e.ref('base.ye')
        origin, destination = e['res.country.state'].create([
            {'name': 'TEST start zone', 'country_id': country.id, 'code': 'PLNA'},
            {'name': 'TEST delivery zone', 'country_id': country.id, 'code': 'PLNB'},
        ])
        warehouse.partner_id.write({'street': 'TEST loading storefront', 'country_id': country.id, 'state_id': origin.id})
        customer = e['res.partner'].create({'name': 'TEST commercial customer'})
        sites = e['res.partner'].create([
            {'name': 'TEST branch A', 'type': 'delivery', 'parent_id': customer.id,
             'street': 'TEST unloading gate A', 'country_id': country.id, 'state_id': destination.id},
            {'name': 'TEST branch B', 'type': 'delivery', 'parent_id': customer.id,
             'street': 'TEST unloading gate B', 'country_id': country.id, 'state_id': destination.id},
        ])
        product = e['product.product'].create({'name': 'TEST weighted item', 'is_storable': True,
                                              'uom_id': e.ref('uom.product_uom_ton').id})
        e['stock.quant']._update_available_quantity(product, warehouse.lot_stock_id, 2)
        orders = e['mg.transport.order'].with_user(manager)
        for site in sites:
            sale = e['sale.order'].create({
                'partner_id': customer.id, 'partner_shipping_id': site.id, 'warehouse_id': warehouse.id,
                'user_id': manager.id, 'order_line': [Command.create({'product_id': product.id, 'product_uom_qty': 1})],
            })
            sale.action_confirm()
            self._complete(sale.picking_ids.filtered(lambda p: p.picking_type_id == warehouse.pick_type_id), 1)
            prepared = sale.picking_ids.filtered(lambda p: p.picking_type_id == warehouse.pack_type_id)
            self._complete(prepared, 1)
            wizard = e['mg.address.transport.wizard'].with_user(manager).create({
                'sale_order_id': sale.id, 'picking_id': prepared.id,
            })
            orders |= orders.browse(wizard.action_create_transport()['res_id'])
        date = fields.Date.today()
        e['mg.address.zone.tariff'].with_user(manager).create({
            'origin_id': origin.id, 'destination_id': destination.id, 'currency_id': orders.currency_id.id,
            'company_id': e.company.id, 'basis': 'per_trip', 'amount': 125, 'valid_from': date, 'valid_until': date,
        })
        fare = e['mg.road.trip.fare'].with_user(manager).create({
            'name': 'TEST ordered plan', 'rate_date': date, 'order_ids': [Command.set(orders.ids)],
        })
        fare.action_quote()
        e['mg.approval.policy'].create({
            'name': 'TEST plan approval', 'company_id': e.company.id,
            'model_id': e['ir.model']._get_id('mg.road.trip.authorization'),
            'minimum_amount': 0, 'quorum': 1, 'approver_ids': [Command.set(approver.ids)],
        })
        auth = e['mg.road.trip.authorization'].with_user(manager).browse(
            fare.action_open_trip_authorization()['res_id'])
        auth.action_submit()
        auth.with_user(approver).action_approve()
        plan = e['mg.road.dispatch.plan'].with_user(manager).browse(auth.action_open_dispatch_plan()['res_id'])
        self.assertEqual(plan.stop_ids.mapped('kind'), ['load', 'unload', 'unload'])
        self.assertEqual(plan.stop_ids[1:].partner_id, sites)
        self.assertEqual(plan.payload_kg, 2000)
        self.assertEqual(plan.freight_amount, 125)
        self.assertEqual(plan.weight_state, 'stock_mass')
        self.assertFalse(orders.mg_loading_sale_id.invoice_ids)
        self.assertFalse(orders.route_id)

    def _assert_independent_approval(self, quote, manager, one, two):
        e = self.env
        model = type(e['mg.road.trip.authorization'])
        original_approve = model.action_approve
        plan_model = e['mg.road.dispatch.plan'].with_user(manager)
        auth = e['mg.road.trip.authorization'].with_user(manager).browse(
            quote.action_open_trip_authorization()['res_id'])
        with self.assertRaises(UserError), self.cr.savepoint():
            auth.action_open_dispatch_plan()
        seen = []

        def with_plan(authorization):
            result = original_approve(authorization)
            if authorization.state != 'approved':
                return result
            source = authorization.source_order_ids
            original_amount = quote.amount
            moves = e['stock.move'].search_count([])
            bills = e['account.move'].search_count([])
            trips = e['mg.transport.trip'].search_count([])
            plan = plan_model.browse(auth.action_open_dispatch_plan()['res_id'])
            seen.append(plan.id)
            self.assertEqual(auth.action_open_dispatch_plan()['res_id'], plan.id)
            self.assertEqual(plan.order_ids, source)
            self.assertEqual(plan.stop_ids.mapped('kind'), ['load', 'unload'])
            self.assertEqual(plan.stop_ids.mapped('sequence'), [10, 20])
            self.assertTrue(all(stop.order_ids == source for stop in plan.stop_ids))
            self.assertEqual(plan.freight_amount, 125)
            self.assertEqual(plan.weight_state, 'unknown')
            self.assertFalse(plan.distance_km)
            self.assertEqual(plan.routing_state, 'pending')
            self.assertFalse(source.route_id)
            self.assertEqual(plan.action_open_sales()['domain'][0][2], source.mg_loading_sale_id.ids)
            self.assertEqual(plan.action_open_pickings()['domain'][0][2], source.mg_loading_picking_id.ids)
            with self.assertRaises(AccessError):
                plan.write({'payload_kg': 1})
            with self.assertRaises(AccessError):
                plan.stop_ids.write({'sequence': 99})
            with self.assertRaises(AccessError):
                plan_model.create({'authorization_id': auth.id})
            with self.assertRaises(AccessError):
                plan.action_open_carrier_purchase()
            source_sites = plan.stop_ids.partner_id
            source_sites.sudo().write({'mg_road_map_export_ok': True})
            with patch('odoo.addons.mg_road_dispatch_plan.models.dispatch_plan.build_group_route',
                       return_value=(182752, 7200, [[42.9, 14.7], [44.4, 14.6]])) as provider:
                plan.sudo()._mg_measure_route('synthetic-only')
                plan.sudo()._mg_measure_route('synthetic-only')
                self.assertEqual(provider.call_count, 1)
                self.assertEqual(len(provider.call_args.args[0]), 2)
            self.assertEqual(plan.routing_state, 'ready')
            self.assertAlmostEqual(plan.distance_km, 182.752)
            self.assertEqual(quote.amount, original_amount)
            self.assertEqual(e['stock.move'].search_count([]), moves)
            self.assertEqual(e['account.move'].search_count([]), bills)
            self.assertEqual(e['mg.transport.trip'].search_count([]), trips)
            other = e['res.company'].create({'name': 'TEST plan isolation'})
            manager.write({'company_ids': [Command.link(other.id)]})
            with self.assertRaises(AccessError):
                plan.with_context(allowed_company_ids=[other.id]).read(['stop_ids'])
            return result

        with patch.object(model, 'action_approve', with_plan):
            super()._assert_independent_approval(quote, manager, one, two)
        self.assertEqual(len(seen), 1)
        self.assertEqual(plan_model.browse(seen[0]).approval_state, 'cancelled')


@tagged('post_install', '-at_install')
class TestOrderedProviderRoute(TransactionCase):

    def test_three_stops_are_submitted_as_one_ordered_truck_route(self):
        points = [[42.9, 14.7], [44.4, 14.6], [44.2, 13.6]]
        stops = [('warehouse', 'YE'), ('first delivery', 'YE'), ('second delivery', 'YE')]
        feature = {
            'geometry': {'type': 'LineString', 'coordinates': points},
            'properties': {
                'summary': {'distance': 323000, 'duration': 16000},
                'segments': [{'distance': 182000}, {'distance': 141000}],
            },
        }
        with patch.object(group_route, '_geocode', side_effect=points) as loc, patch.object(
                group_route, '_json', return_value=[feature]) as vendor:
            distance, duration, shape = group_route.build_group_route(stops, 'synthetic-only')
            self.assertEqual((distance, duration, shape), (323000, 16000, points))
            self.assertEqual(loc.call_count, 3)
            self.assertEqual(vendor.call_count, 1)
            self.assertEqual(vendor.call_args.kwargs['json']['coordinates'], points)
            self.assertIn('driving-hgv', vendor.call_args.args[1])
        feature['properties']['segments'] = [{'distance': 323000}]
        with patch.object(group_route, '_geocode', side_effect=points), patch.object(
                group_route, '_json', return_value=[feature]):
            with self.assertRaisesRegex(group_route.RoutingError, 'provider'):
                group_route.build_group_route(stops, 'synthetic-only')
