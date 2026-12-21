from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPortGoodsAllocation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.actor = new_test_user(e, login='goods_alloc_manager', groups=(
            'mg_logistics_core.group_logistics_manager,stock.group_stock_manager,purchase.group_purchase_manager'))
        cls.receiving = new_test_user(e, login='goods_alloc_receiving', groups=(
            'mg_logistics_core.group_logistics_manager,stock.group_stock_user,purchase.group_purchase_user'))
        cls.port = e['stock.warehouse'].search([('company_id', '=', e.company.id)], limit=1)
        cls.port.reception_steps = 'one_step'
        cls.tonne = e.ref('uom.product_uom_ton')
        cls.vendor = e['res.partner'].create({'name': 'Synthetic allocation supplier'})
        cls.product = e['product.product'].create({'name': 'Synthetic allocation cargo',
                                                   'is_storable': True, 'uom_id': cls.tonne.id})
        cls.origin, cls.destination = e['mg.location'].create([
            {'name': code, 'code': code, 'kind': 'port', 'country_id': e.ref('base.ye').id}
            for code in ('ALLOC-LOAD', 'ALLOC-PORT')])
        cls.allocation = e['mg.port.goods.allocation'].with_user(cls.actor)
        cls.evidence = e['mg.port.receipt.evidence'].with_user(cls.receiving)

    def _cargo(self, quantity):
        ship = self.env['mg.shipment'].with_user(self.actor).create({
            'partner_id': self.vendor.id, 'origin_id': self.origin.id, 'destination_id': self.destination.id,
            'mg_port_warehouse_id': self.port.id,
            'line_ids': [Command.create({'name': 'Synthetic goods', 'product_id': self.product.id,
                                         'uom_id': self.tonne.id, 'quantity': quantity})],
            'leg_ids': [Command.create({'name': 'Synthetic sea leg', 'mode': 'sea',
                                        'origin_id': self.origin.id, 'destination_id': self.destination.id})],
        })
        return ship.line_ids

    def _purchase(self, quantity):
        order = self.env['purchase.order'].with_user(self.actor).create({
            'partner_id': self.vendor.id, 'picking_type_id': self.port.in_type_id.id,
            'order_line': [Command.create({'product_id': self.product.id, 'product_uom_id': self.tonne.id,
                                           'product_qty': quantity, 'price_unit': 300})],
        })
        order.button_confirm()
        return order.order_line

    def _allocate(self, cargo, po, quantity):
        return self.allocation.create({'shipment_line_id': cargo.id, 'purchase_line_id': po.id, 'quantity': quantity})

    def _receive(self, line):
        picking = line.order_id.picking_ids
        picking.action_assign()
        move = picking.move_ids
        move.quantity = line.product_qty
        move.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(move.state, 'done')
        return move

    def test_two_shipments_share_one_purchase_without_exceeding_it(self):
        first, second = self._cargo(60), self._cargo(50)
        po = self._purchase(100)
        self._allocate(first, po, 60)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._allocate(second, po, 41)
        allocation = self._allocate(second, po, 40)
        self.assertEqual(allocation.purchase_uom_id, self.tonne)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._allocate(second, po, 1)
        with self.assertRaises(UserError), self.cr.savepoint():
            po.write({'product_qty': 99})
        with self.assertRaises(UserError), self.cr.savepoint():
            first.write({'quantity': 61})
        self.assertFalse(self.allocation.with_user(self.receiving).search([('id', '=', allocation.id)]))
        with self.assertRaises(AccessError), self.cr.savepoint():
            allocation.write({'quantity': 1})

    def test_receipt_matches_purchase_and_allocation_not_just_goods(self):
        po, other, excessive = self._purchase(40), self._purchase(30), self._purchase(20)
        cargo = self._cargo(100)
        self._allocate(cargo, po, 40)
        self._allocate(cargo, excessive, 10)
        accepted, wrong, oversized = self._receive(po), self._receive(other), self._receive(excessive)
        unscoped = self._cargo(100)
        before = self.env['stock.move'].search_count([])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.evidence.create({'shipment_line_id': unscoped.id, 'move_id': accepted.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.evidence.create({'shipment_line_id': cargo.id, 'move_id': wrong.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.evidence.create({'shipment_line_id': cargo.id, 'move_id': oversized.id})
        receipt = self.evidence.create({'shipment_line_id': cargo.id, 'move_id': accepted.id})
        self.assertEqual(receipt.receipt_quantity, 40)
        self.assertEqual(self.env['stock.move'].search_count([]), before)
        self.assertEqual(len(self.evidence.search([('shipment_line_id', '=', cargo.id)])), 1)
