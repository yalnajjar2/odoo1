from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestAddressTripDraft(TransactionCase):

    def _complete(self, picking, qty):
        picking.action_assign()
        picking.move_ids.quantity = qty
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')

    def test_two_loading_sources_create_one_native_draft_without_route(self):
        e = self.env
        groups = ('mg_land_transport.group_transport_manager,stock.group_stock_user,'
                  'account.group_account_readonly,sales_team.group_sale_salesman_all_leads,fleet.fleet_group_user')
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
        brand = e['fleet.vehicle.model.brand'].create({'name': 'Synthetic draft fleet'})
        model = e['fleet.vehicle.model'].create({'name': 'Synthetic truck', 'brand_id': brand.id})
        truck = e['fleet.vehicle'].create({'model_id': model.id, 'company_id': e.company.id})
        driver = e['mg.transport.driver'].create({
            'company_id': e.company.id, 'partner_id': e['res.partner'].create({'name': 'Synthetic driver'}).id,
            'license_number': 'SYNTH-LIC', 'license_expiry': date + timedelta(days=90),
        })
        now = fields.Datetime.now()
        fields_for_wizard = {
            'company_id': e.company.id, 'plan_id': plan.id, 'vehicle_id': truck.id, 'driver_id': driver.id,
            'planned_start': now, 'planned_end': now + timedelta(hours=4),
        }
        wizard = e['mg.address.trip.draft.wizard'].with_user(manager).create(fields_for_wizard)
        trip_model = e['mg.transport.trip'].with_user(manager)
        with self.assertRaisesRegex(ValidationError, 'current measured'), self.cr.savepoint():
            wizard.action_create_draft()
        with self.assertRaises(AccessError), self.cr.savepoint():
            trip_model.with_context(default_mg_dispatch_plan_id=plan.id).create({})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trip_model.create({})
        plan.stop_ids.partner_id.sudo().write({'mg_road_map_export_ok': True})
        with patch('odoo.addons.mg_road_dispatch_plan.models.dispatch_plan.build_group_route',
                   return_value=(150000, 7200, [[42.9, 14.7], [44.4, 14.6]])) as provider:
            plan.sudo()._mg_measure_route('synthetic-only')
        self.assertEqual(provider.call_count, 1)
        original_address = sites[0].street
        with self.assertRaises(UserError), self.cr.savepoint():
            sites[0].street = 'Synthetic changed destination'
            wizard.action_create_draft()
        self.assertEqual(sites[0].street, original_address)
        records = ('stock.move', 'stock.picking', 'account.move', 'mg.transport.route')
        counts = {name: e[name].search_count([]) for name in records}
        trip = trip_model.browse(wizard.action_create_draft()['res_id'])
        self.assertEqual(wizard.action_create_draft()['res_id'], trip.id)
        self.assertEqual(plan.action_open_native_draft()['res_id'], trip.id)
        self.assertFalse(trip.route_id)
        self.assertEqual(trip.state, 'draft')
        self.assertFalse(trip.actual_start)
        self.assertEqual(trip.mg_plan_stop_ids, plan.stop_ids)
        self.assertEqual(trip.mg_plan_order_ids, orders)
        self.assertEqual(trip.mg_plan_picking_ids, orders.mg_loading_picking_id)
        self.assertEqual(trip.mg_plan_payload_kg, 2000)
        self.assertEqual(trip.mg_plan_distance_km, 150)
        self.assertEqual({name: e[name].search_count([]) for name in records}, counts)
        with self.assertRaises(ValidationError):
            trip.action_assign()
        with self.assertRaises(AccessError):
            trip.write({'driver_id': driver.id})
        operator = new_test_user(e, login='synthetic_no_draft_manager', groups='mg_land_transport.group_transport_user')
        self.assertFalse(trip_model.with_user(operator).search([('id', '=', trip.id)]))
        with self.assertRaises(AccessError):
            trip.with_user(operator).read(['mg_dispatch_plan_id'])
