from unittest.mock import patch

from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged

from odoo.addons.mg_sale_address_transport.tests import test_predeparture_native


@tagged('post_install', '-at_install')
class TestRoadPurchaseTrace(test_predeparture_native.TestNativeLoadBeforeDelivery):
    """Exercise the purchase bridge against the actual stock + sales + approval flow."""

    def test_purchase_trace_inside_native_trip_lifecycle(self):
        super().test_two_internal_load_batches_leave_customer_delivery_unvalidated()

    def _assert_independent_approval(self, quote, manager, one, two):
        cls = type(self.env['mg.road.trip.authorization'])
        sign = cls.action_approve
        checked = []

        def after_sign(auth):
            result = sign(auth)
            if auth.state == 'approved':
                checked.append(auth.id)
                self._exercise_confirmed_purchase_link(auth)
            return result

        with patch.object(cls, 'action_approve', after_sign):
            super()._assert_independent_approval(quote, manager, one, two)
        self.assertEqual(len(checked), 1)

    def _exercise_confirmed_purchase_link(self, authorization):
        e = self.env
        buyer = new_test_user(e, login='road_trace_dual_manager', groups=(
            'purchase.group_purchase_manager,mg_land_transport.group_transport_manager,'
            'stock.group_stock_user,sales_team.group_sale_salesman_all_leads,account.group_account_readonly'
        ))
        unprivileged = new_test_user(e, login='road_trace_only_transport', groups=(
            'mg_land_transport.group_transport_manager,stock.group_stock_user'
        ))
        service, goods = e['product.product'].create([
            {'name': 'TEST third-party haulage', 'type': 'service', 'purchase_ok': True},
            {'name': 'TEST physical replacement part', 'type': 'consu', 'purchase_ok': True, 'is_storable': True},
        ])
        vendor = e['res.partner'].create({'name': 'TEST independent carrier'})
        P = e['purchase.order'].with_user(buyer)
        order = P.create({
            'partner_id': vendor.id, 'company_id': e.company.id,
            'order_line': [
                Command.create({'product_id': service.id, 'product_qty': 1, 'price_unit': 75}),
                Command.create({'product_id': goods.id, 'product_qty': 2, 'price_unit': 20}),
            ],
        })
        service_line = order.order_line.filtered(lambda line: line.product_id == service)
        goods_line = order.order_line - service_line
        trace = e['mg.road.purchase.trace'].with_user(buyer)
        values = {'authorization_id': authorization.id, 'purchase_line_id': service_line.id}
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trace.create(values)
        order.button_confirm()
        self.assertEqual(order.state, 'purchase')
        self.assertEqual(order.picking_ids.move_ids.product_id, goods)
        sale_before = authorization.fare_id.order_ids.mg_loading_sale_id.invoice_ids
        accounts = e['account.move'].search_count([])
        stock_moves = e['stock.move'].search_count([])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trace.create(dict(values, purchase_line_id=goods_line.id))
        with self.assertRaises(AccessError), self.cr.savepoint():
            trace.with_user(unprivileged).create(values)
        linked = trace.create(values)
        self.assertEqual(linked.purchase_order_id, order)
        self.assertEqual(linked.carrier_id.id, vendor.id)
        self.assertEqual(linked.purchase_state, 'purchase')
        with self.assertRaises(UniqueViolation), self.cr.savepoint():
            trace.create(values)
        other = e['res.company'].create({'name': 'TEST inaccessible transport documents'})
        buyer.write({'company_ids': [Command.link(other.id)]})
        isolated = linked.with_context(allowed_company_ids=[other.id])
        self.assertFalse(isolated.search([('id', '=', linked.id)]))
        with self.assertRaises(AccessError):
            isolated.read(['purchase_line_id'])
        self.assertFalse(trace.with_user(unprivileged).search([('id', '=', linked.id)]))
        with self.assertRaises(AccessError):
            linked.with_user(unprivileged).read(['purchase_line_id'])
        with self.assertRaises(AccessError):
            linked.write({'purchase_line_id': goods_line.id})
        self.assertEqual(e['account.move'].search_count([]), accounts)
        self.assertEqual(e['stock.move'].search_count([]), stock_moves)
        self.assertEqual(authorization.fare_id.order_ids.mg_loading_sale_id.invoice_ids, sale_before)
        self.assertEqual(authorization.amount, 125)
        self.assertFalse(order.invoice_ids)
        action = authorization.with_user(buyer).action_open_purchase_trace()
        self.assertEqual(trace.search(action['domain']), linked)
        order.button_cancel()
        self.assertEqual(linked.purchase_state, 'cancel')
