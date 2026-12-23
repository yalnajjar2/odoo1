from datetime import timedelta
from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestMarineSupply(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.buyer = new_test_user(cls.env, login='marine_buyer',
            groups='mg_maritime_security.group_fleet_wide,mg_logistics_core.group_logistics_manager,purchase.group_purchase_user')
        kind = cls.env['mg.vessel.type'].create({'name': 'RFQ test'})
        cls.ship = cls.env['mg.vessel'].create({'name': 'Test ship', 'code': 'RFQ-A', 'vessel_type_id': kind.id})
        cls.port = cls.env['mg.location'].create({'name': 'Test port', 'code': 'TEST-RFQ', 'country_id': cls.env.ref('base.tr').id})
        cls.part = cls.env['product.product'].create({'name': 'Test bearing', 'purchase_ok': True})
        cls.vendors = cls.env['res.partner'].create([{'name': 'Test vendor A'}, {'name': 'Test vendor B'}])
        cls.model = cls.env['mg.marine.requisition'].with_user(cls.buyer)
        cls.values = {'name': 'TEST-RFQ', 'vessel_id': cls.ship.id, 'port_id': cls.port.id,
                      'product_id': cls.part.id, 'quantity': 4,
                      'required_at': fields.Datetime.now() + timedelta(days=10),
                      'vendor_ids': [Command.set(cls.vendors.ids)]}

    def test_native_quotes_retry(self):
        req = self.model.create(self.values)
        action = req.action_quotes()
        self.assertEqual(action, req.action_quotes())
        orders = req.order_ids
        self.assertEqual(len(orders), 2)
        self.assertEqual(set(orders.partner_id.ids), set(self.vendors.ids))
        for order in orders:
            self.assertEqual(order.state, 'draft')
            self.assertEqual(order.order_line.product_qty, 4)
            self.assertEqual(order.order_line.product_id, self.part)
            self.assertEqual(order.order_line.date_planned, req.required_at)
            self.assertFalse(order.picking_ids)
        with self.assertRaises(AccessError):
            orders.write({'mg_supply_id': False})
        with self.assertRaises(ValidationError):
            orders.write({'partner_id': self.vendors[0].id})
        with self.assertRaises(ValidationError):
            req.write({'quantity': 3})

    def test_missing_role(self):
        req = self.model.create(self.values)
        user = new_test_user(self.env, login='nonbuyer', groups='mg_maritime_security.group_fleet_wide,mg_logistics_core.group_logistics_manager')
        with self.assertRaises(AccessError):
            req.with_user(user).action_quotes()
        self.assertFalse(req.order_ids)

    def test_invalid_sources(self):
        with self.assertRaises(ValidationError):
            self.model.create(dict(self.values, quantity=0))
        req = self.model.create(self.values)
        self.port.kind = 'city'
        with self.assertRaises(ValidationError):
            req.action_quotes()
        self.assertFalse(req.order_ids)

    def test_restricted_native_orders(self):
        user = new_test_user(self.env, login='restricted_buyer',
            groups='mg_maritime_security.group_vessel_restricted,purchase.group_purchase_user')
        req = self.model.create(self.values)
        req.action_quotes()
        with self.assertRaises(AccessError):
            req.order_ids.with_user(user).read(['name'])
        with self.assertRaises(AccessError):
            req.order_ids.order_line.with_user(user).read(['product_qty'])
        ordinary = self.env['purchase.order'].with_user(user).create({'partner_id': self.vendors[0].id})
        self.assertEqual(ordinary.state, 'draft')

    def _bids(self):
        req = self.model.create(self.values)
        req.action_quotes()
        manager = new_test_user(self.env, login='marine_review',
            groups='mg_maritime_security.group_fleet_wide,mg_logistics_core.group_logistics_manager,purchase.group_purchase_manager')
        first, second = req.order_ids
        first.order_line.price_unit = 20
        second.order_line.price_unit = 25
        first.mg_reason = 'Lower cost'
        return req, first, second, manager

    def test_single_selection(self):
        req, first, second, manager = self._bids()
        with self.assertRaises(AccessError):
            first.action_mg_select()
        first.with_user(manager).action_mg_select()
        self.assertEqual(req.winner_id, first)
        with self.assertRaises(ValidationError):
            second.button_confirm()
        with self.assertRaises(AccessError):
            first.write({'state': 'purchase'})
        with self.assertRaises(ValidationError):
            first.order_line.price_unit = 99
        first.with_user(manager).button_confirm()
        self.assertEqual(first.state, 'purchase')
        with self.assertRaises(ValidationError):
            first.write({'state': 'draft'})
        with self.assertRaises(AccessError):
            first.write({'state': 'cancel'})
        with self.assertRaises(ValidationError):
            req.with_user(manager).action_revoke()

    def test_revoke_and_reprice(self):
        req, first, second, manager = self._bids()
        first.with_user(manager).action_mg_select()
        req.with_user(manager).action_revoke()
        first.order_line.price_unit = 27
        with self.assertRaises(ValidationError):
            first.button_confirm()
        second.mg_reason = 'Revised competition'
        second.with_user(manager).action_mg_select()
        self.assertEqual(req.winner_id, second)

    def test_manager_cannot_select_own_requisition(self):
        manager = new_test_user(self.env, login='self_manager',
            groups='mg_maritime_security.group_fleet_wide,mg_logistics_core.group_logistics_manager,purchase.group_purchase_manager')
        req = self.model.with_user(manager).create(self.values)
        req.action_quotes()
        offer = req.order_ids[0]
        offer.order_line.price_unit = 10
        offer.mg_reason = 'Self'
        with self.assertRaises(AccessError):
            offer.action_mg_select()
        with self.assertRaises(ValidationError):
            req.write({'winner_id': offer.id})
