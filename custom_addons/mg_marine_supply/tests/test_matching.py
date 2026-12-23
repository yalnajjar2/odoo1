from odoo import Command, fields
from odoo.addons.account.tests.common import AccountTestInvoicingCommon
from odoo.exceptions import ValidationError
from odoo.tests import tagged, new_test_user


@tagged('post_install', '-at_install')
class TestMarineMatch(AccountTestInvoicingCommon):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        env = cls.env(su=True)
        reviewer = new_test_user(env, login='supply_match_reviewer',
            groups='mg_maritime_security.group_fleet_wide,mg_logistics_core.group_logistics_manager,purchase.group_purchase_manager',
            company_id=env.company.id, company_ids=[Command.set(env.company.ids)])
        kind = env['mg.vessel.type'].create({'name': 'Supply test'})
        ship = env['mg.vessel'].create({'name': 'Test supply', 'code': 'MATCH', 'vessel_type_id': kind.id})
        port = env['mg.location'].create({'name': 'Test port', 'code': 'MATCH', 'country_id': env.ref('base.tr').id})
        cls.part = env['product.product'].create({'name': 'Valve', 'is_storable': True, 'supplier_taxes_id': False})
        req = env['mg.marine.requisition'].create({
            'name': 'Match', 'vessel_id': ship.id, 'port_id': port.id, 'product_id': cls.part.id,
            'quantity': 5, 'required_at': fields.Datetime.now(), 'vendor_ids': [Command.set(cls.partner_a.ids)]})
        req.action_quotes()
        cls.order = req.order_ids
        cls.line = cls.order.order_line
        cls.line.write({'price_unit': 10, 'tax_ids': [Command.clear()]})
        cls.order.mg_reason = 'Test supply'
        cls.order.with_user(reviewer).action_mg_select()
        cls.order.with_user(reviewer).button_confirm()

    def _bill(self, qty, price=10, kind='in_invoice'):
        return self.env['account.move'].create({
            'move_type': kind, 'partner_id': self.order.partner_id.id,
            'currency_id': self.order.currency_id.id, 'invoice_date': fields.Date.today(),
            'invoice_line_ids': [Command.create({'product_id': self.part.id, 'purchase_line_id': self.line.id,
                'quantity': qty, 'price_unit': price, 'tax_ids': [Command.clear()],
                'product_uom_id': self.line.product_uom_id.id})]})

    def _receive(self):
        move = self.line.move_ids
        move.quantity = 3
        move.picked = True
        move._action_done()
        self.assertEqual(self.line.qty_received, 3)

    def test_partial_and_credit(self):
        self._receive()
        first = self._bill(2)
        excess = self._bill(2)
        first.action_post()
        self.assertEqual(self.line.mg_receipt_gap, 1)
        with self.assertRaises(ValidationError):
            excess.action_post()
        self.assertEqual(excess.state, 'draft')
        self._bill(1, kind='in_refund').action_post()
        excess.action_post()
        self.assertEqual(self.line.mg_posted_qty, 3)

    def test_price_and_missing_receipt(self):
        with self.assertRaises(ValidationError):
            self._bill(1).action_post()
        self._receive()
        with self.assertRaises(ValidationError):
            self._bill(1, price=11).action_post()

    def _return(self, qty):
        source = self.line.move_ids.filtered(lambda m: m.state == 'done')
        returned = source.copy({
            'picking_id': False, 'product_uom_qty': qty, 'origin_returned_move_id': source.id,
            'location_id': source.location_dest_id.id, 'location_dest_id': source.location_id.id,
            'purchase_line_id': self.line.id, 'to_refund': True})
        returned._action_confirm(merge=False)
        returned.quantity = qty
        returned.picked = True
        returned._action_done()

    def test_supplier_return_reduces_receivable_quantity(self):
        self._receive()
        self._return(1)
        self.assertEqual(self.line.qty_received, 2)
        with self.assertRaises(ValidationError):
            self._bill(3).action_post()
        self._bill(2).action_post()
        self.assertEqual(self.line.mg_receipt_gap, 0)

    def test_split_credits_after_return(self):
        self._receive()
        self._bill(3).action_post()
        self._return(2)
        self.assertEqual(self.line.mg_receipt_gap, -2)
        self._bill(1, kind='in_refund').action_post()
        self.assertEqual(self.line.mg_receipt_gap, -1)
        self._bill(1, kind='in_refund').action_post()
        self.assertEqual(self.line.mg_receipt_gap, 0)
        with self.assertRaises(ValidationError):
            self._bill(2, kind='in_refund').action_post()
