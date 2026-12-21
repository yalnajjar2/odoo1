from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError
from odoo.tests import tagged

from odoo.addons.mg_sale_address_transport.tests import test_predeparture_native


@tagged('post_install', '-at_install')
class TestNativeStockMass(test_predeparture_native.TestNativeLoadBeforeDelivery):

    def _run_source(self, case):
        self.mass_case = case
        product_model = type(self.env['product.product'])
        original_create = product_model.create

        def create_product(model, values):
            is_bulk = isinstance(values, list)
            records = []
            for value in values if is_bulk else [values]:
                value = dict(value)
                if value.get('name') == 'Load evidence cargo':
                    if case == 'ton':
                        value['uom_id'] = self.env.ref('uom.product_uom_ton').id
                    if case == 'reference':
                        value['weight'] = 19.5
                records.append(value)
            return original_create(model, records if is_bulk else records[0])

        with patch.object(product_model, 'create', create_product):
            super().test_two_internal_load_batches_leave_customer_delivery_unvalidated()

    def test_partial_movements_tonne_to_kg(self):
        self._run_source('ton')

    def test_captured_reference_unchanged_by_product_edit(self):
        self._run_source('reference')

    def test_missing_source_weight_is_not_an_accepted_zero(self):
        self._run_source('unknown')

    def _complete(self, transfer, quantity):
        warehouse = transfer.picking_type_id.warehouse_id
        if self.mass_case == 'reference' and transfer.picking_type_id == warehouse.pack_type_id:
            transfer.move_ids.product_id.weight = 19.5
            result = super()._complete(transfer, quantity)
            transfer.move_ids.product_id.weight = 900
            return result
        return super()._complete(transfer, quantity)

    def _assert_readiness_without_reservation(self, quote, manager, ship_to, country):
        order_a, order_b = quote.order_ids.sorted(lambda order: order.line_ids.quantity)
        lines = (order_a | order_b).line_ids
        self.assertEqual(lines.mapped('quantity'), [2, 3])
        self.assertEqual(lines.mg_loading_move_id.mapped('quantity'), [2, 3])
        self.assertEqual(lines.product_id, lines.mg_loading_move_id.product_id)
        self.assertFalse((order_a | order_b).route_id)
        self.assertFalse((order_a | order_b).invoice_id)
        self.assertEqual(quote.amount, 125)
        with self.assertRaises(AccessError):
            lines.write({'mg_stock_weight_kg': 950})
        with self.assertRaises(AccessError):
            lines.mg_loading_move_id.write({'mg_road_mass_snapshot': {}})
        if self.mass_case == 'ton':
            self.assertEqual((order_a | order_b).mapped('mg_loading_net_weight_kg'), [2000, 3000])
            self.assertEqual(lines.mapped('mg_stock_weight_basis'), ['stock_mass', 'stock_mass'])
            self.assertEqual(lines.mapped('unit_weight_kg'), [1000, 1000])
            probe = self.env['mg.road.readiness.wizard'].with_user(manager).new({'fare_id': quote.id})
            self.assertEqual(probe._mg_authoritative_batch_mass(), 5000)
            self._assert_stock_mass_overrides_forged_input(quote, manager)
        elif self.mass_case == 'reference':
            self.assertEqual((order_a | order_b).mapped('mg_loading_net_weight_kg'), [39, 58.5])
            self.assertEqual(lines.mapped('mg_stock_weight_basis'), ['product_reference', 'product_reference'])
            self.assertEqual(lines.product_id.weight, 900)
            probe = self.env['mg.road.readiness.wizard'].with_user(manager).new({'fare_id': quote.id})
            self.assertFalse(probe._mg_authoritative_batch_mass())
        else:
            self.assertEqual((order_a | order_b).mapped('mg_loading_mass_state'), ['incomplete', 'incomplete'])
        for line in lines:
            self.assertEqual(line.mg_loading_move_id.mg_road_mass_snapshot['quantity'], line.quantity)

    def _assert_stock_mass_overrides_forged_input(self, quote, manager):
        e = self.env
        e.company.mg_enforce_native_road_weight = True
        category = e['mg.driver.license.category'].create({'name': 'TEST mass', 'code': 'MASS-H'})
        driver = e['mg.transport.driver'].create({
            'partner_id': e['res.partner'].create({'name': 'TEST mass driver'}).id,
            'license_number': 'MASS-ONLY', 'available': True,
            'license_expiry': fields.Date.today() + timedelta(days=10),
            'license_category_ids': [Command.set(category.ids)],
        })
        brand = e['fleet.vehicle.model.brand'].create({'name': 'TEST mass truck'})
        model = e['fleet.vehicle.model'].create({'name': 'TEST mass model', 'brand_id': brand.id})
        truck = e['fleet.vehicle'].create({
            'company_id': e.company.id, 'model_id': model.id, 'mg_readiness': 'ready',
            'mg_max_weight_kg': 4999, 'mg_max_volume_m3': 10,
            'mg_permit_expiry': fields.Date.today() + timedelta(days=10),
        })
        start = fields.Datetime.now() + timedelta(days=1)
        check = e['mg.road.readiness.wizard'].with_user(manager).create({
            'fare_id': quote.id, 'vehicle_id': truck.id, 'driver_id': driver.id,
            'category_id': category.id, 'planned_start': start, 'planned_end': start + timedelta(hours=1),
            'payload_kg': 1, 'volume_m3': 2,
        })
        with self.assertRaisesRegex(UserError, 'يتجاوز السعة'):
            check.action_check()
        self.assertEqual(check.payload_kg, 5000)
        truck.mg_max_weight_kg = 5000
        check.payload_kg = 2
        self.assertEqual(check.action_check()['params']['type'], 'success')
        self.assertEqual(check.payload_kg, 5000)
        self.assertFalse(quote.order_ids.invoice_id)
