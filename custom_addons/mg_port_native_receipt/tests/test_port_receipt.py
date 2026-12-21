from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestNativePortReceipt(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.actor = new_test_user(e, login='test_port_receipt_controller', groups=(
            'mg_logistics_core.group_logistics_manager,stock.group_stock_manager,purchase.group_purchase_manager'))
        cls.no_operations = new_test_user(e, login='test_port_no_purchase', groups=(
            'mg_logistics_core.group_logistics_manager,stock.group_stock_user'))
        cls.port = e['stock.warehouse'].search([('company_id', '=', e.company.id)], limit=1)
        cls.port.reception_steps = 'one_step'
        cls.no_management = new_test_user(e, login='test_port_plain_logistics', groups=(
            'mg_logistics_core.group_logistics_user,stock.group_stock_user'))
        cls.tonne = e.ref('uom.product_uom_ton')
        cls.vendor = e['res.partner'].create({'name': 'TEST external goods supplier'})
        cls.cargo = e['product.product'].create({'name': 'TEST port cargo', 'is_storable': True,
                                               'uom_id': cls.tonne.id, 'purchase_ok': True})
        cls.origin, cls.destination = e['mg.location'].create([
            {'name': name, 'code': code, 'kind': 'port', 'country_id': e.ref('base.ye').id} for name, code in (
                ('TEST export port', 'TAEX'), ('TEST import port', 'TAIM'))
        ])

    def _shipment(self, qty=100):
        return self.env['mg.shipment'].with_user(self.actor).create({
            'partner_id': self.vendor.id, 'origin_id': self.origin.id, 'destination_id': self.destination.id,
            'mg_port_warehouse_id': self.port.id,
            'line_ids': [Command.create({'name': 'TEST steel shipment', 'product_id': self.cargo.id,
                                         'uom_id': self.tonne.id, 'quantity': qty})],
        })

    def _receive(self, qty):
        purchase = self.env['purchase.order'].with_user(self.actor).create({
            'partner_id': self.vendor.id, 'picking_type_id': self.port.in_type_id.id,
            'order_line': [Command.create({'product_id': self.cargo.id, 'product_qty': qty,
                                           'product_uom_id': self.tonne.id, 'price_unit': 500})],
        })
        purchase.button_confirm()
        picking = purchase.picking_ids
        self.assertEqual(len(picking), 1)
        self._finish(picking, qty)
        return picking

    def _finish(self, picking, qty):
        picking.action_assign()
        moves = picking.move_ids
        self.assertEqual(len(moves), 1)
        moves.quantity = qty
        moves.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')

    def _stock(self, location):
        value = self.env['stock.quant']._get_available_quantity(self.cargo, location, strict=True)
        return round(value, 6)

    def _transfer(self, stock_from, stock_to):
        p = self.env['stock.picking'].with_user(self.actor).create({
            'picking_type_id': self.port.int_type_id.id, 'location_id': stock_from.id,
            'location_dest_id': stock_to.id,
            'move_ids': [Command.create({
                'product_id': self.cargo.id, 'product_uom_qty': 35, 'product_uom': self.tonne.id,
                'location_id': stock_from.id, 'location_dest_id': stock_to.id,
            })],
        })
        p.action_confirm()
        self._finish(p, 35)
        return p

    def test_100_receipt_remains_stock_and_35_are_later_transferred_independently(self):
        e = self.env
        shipment = self._shipment()
        initial_trips = e['mg.transport.trip'].search_count([])
        initial_orders = e['mg.transport.order'].search_count([])
        initial_invoices = e['account.move'].search_count([])
        picking = self._receive(100)
        before = e['stock.picking'].search_count([])
        receipt = e['mg.port.receipt.evidence'].with_user(self.actor).create({
            'shipment_line_id': shipment.line_ids.id, 'move_id': picking.move_ids.id,
        })
        self.assertEqual(receipt.purchase_order_id, picking.move_ids.purchase_line_id.order_id)
        self.assertEqual(receipt.receipt_quantity, 100)
        self.assertEqual(receipt.warehouse_id, self.port)
        self.assertEqual(shipment.state, 'draft')
        self.assertEqual(self._stock(self.port.lot_stock_id), 100)
        self.assertEqual(e['stock.picking'].search_count([]), before)
        self.assertEqual(e['mg.transport.trip'].search_count([]), initial_trips)
        self.assertEqual(e['mg.transport.order'].search_count([]), initial_orders)
        self.assertEqual(e['account.move'].search_count([]), initial_invoices)

        warehouse = e['stock.warehouse'].create({'name': 'TEST inland destination', 'code': 'TINL', 'company_id': e.company.id})
        transit = e['stock.location'].create({'name': 'TEST company-internal transit', 'usage': 'transit', 'company_id': e.company.id})
        self._transfer(self.port.lot_stock_id, transit)
        self.assertEqual(self._stock(self.port.lot_stock_id), 65)
        self.assertEqual(self._stock(transit), 35)
        self.assertEqual(self._stock(warehouse.lot_stock_id), 0)
        self._transfer(transit, warehouse.lot_stock_id)
        self.assertEqual(self._stock(self.port.lot_stock_id), 65)
        self.assertEqual(self._stock(transit), 0)
        self.assertEqual(self._stock(warehouse.lot_stock_id), 35)
        self.assertEqual(receipt.receipt_quantity, 100)
        self.assertEqual(e['mg.transport.trip'].search_count([]), initial_trips)
        self.assertEqual(e['mg.transport.order'].search_count([]), initial_orders)

    def test_scope_duplicate_and_preserved_history(self):
        e = self.env
        shipment = self._shipment()
        too_small = self._shipment(90)
        with self.assertRaises(AccessError):
            shipment.with_user(self.no_management).write({'mg_port_warehouse_id': False})
        p = self._receive(100)
        evidence = e['mg.port.receipt.evidence'].with_user(self.actor)
        attrs = {'shipment_line_id': shipment.line_ids.id, 'move_id': p.move_ids.id}
        with self.assertRaises(ValidationError), self.cr.savepoint():
            evidence.create(dict(attrs, shipment_line_id=too_small.line_ids.id))
        with self.assertRaises(AccessError), self.cr.savepoint():
            evidence.with_user(self.no_operations).create(attrs)
        linked = evidence.create(attrs)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            evidence.create(attrs)
        with self.assertRaises(AccessError):
            linked.with_user(self.no_operations).read(['receipt_quantity'])
        self.assertFalse(evidence.with_user(self.no_operations).search([('id', '=', linked.id)]))
        with self.assertRaises(AccessError):
            linked.write({'receipt_quantity': 12})
        with self.assertRaises(UserError):
            shipment.line_ids.write({'quantity': 140})
        with self.assertRaises(UserError):
            shipment.write({'mg_port_warehouse_id': False})
        other = e['res.company'].create({'name': 'TEST isolated port company'})
        self.actor.write({'company_ids': [Command.link(other.id)]})
        isolated = linked.with_context(allowed_company_ids=[other.id])
        self.assertFalse(isolated.search([('id', '=', linked.id)]))
        with self.assertRaises(AccessError):
            isolated.read(['receipt_quantity'])
