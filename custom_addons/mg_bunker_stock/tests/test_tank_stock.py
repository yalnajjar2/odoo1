from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestBunkerStock(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        kind = e['mg.vessel.type'].create({'name': 'Stock integration vessel type'})
        cls.vessel = e['mg.vessel'].create({'name': 'Stock vessel', 'code': 'BS-1', 'vessel_type_id': kind.id})
        cls.kg = e.ref('uom.product_uom_kgm')
        cls.product = e['product.product'].create({'name': 'Fuel by mass', 'uom_id': cls.kg.id, 'is_storable': True})
        cls.stock, cls.tank_location, cls.secondary = e['stock.location'].create([
            {'name': name, 'usage': 'internal', 'company_id': e.company.id}
            for name in ('Test shore fuel', 'Test vessel tank', 'Test spare tank')
        ])
        cls.stock_user = new_test_user(e, login='bunker_stock_read',
            groups='mg_logistics_core.group_logistics_manager,stock.group_stock_user')
        cls.stock_manager = new_test_user(e, login='bunker_stock_manager',
            groups='mg_logistics_core.group_logistics_manager,stock.group_stock_manager')
        cls.logistics_user = new_test_user(e, login='bunker_logistics_read',
            groups='mg_logistics_core.group_logistics_user')

    def _tank(self, **values):
        return self.env['mg.bunker.tank'].with_user(self.stock_manager).create({
            'name': 'Tank', 'code': 'STOCK', 'vessel_id': self.vessel.id,
            'product_id': self.product.id, 'capacity': 100, 'uom_id': self.kg.id,
            'specification_reference': 'Synthetic drawing', **values,
        })

    def test_native_done_transfer_changes_book_not_reading(self):
        tank = self._tank(inventory_location_id=self.tank_location.id)
        self.assertTrue(tank.book_balance_available)
        self.assertEqual(tank.book_balance, 0)
        self.env['stock.quant']._update_available_quantity(self.product, self.stock, 12)
        move = self.env['stock.move'].create({
            'product_id': self.product.id, 'product_uom': self.kg.id, 'product_uom_qty': 12,
            'location_id': self.stock.id, 'location_dest_id': self.tank_location.id,
        })
        move._action_confirm()
        move._action_assign()
        tank.invalidate_recordset(['book_balance', 'book_balance_available'])
        self.assertEqual(tank.book_balance, 0)
        move.quantity = 12
        move.picked = True
        move._action_done()
        tank.invalidate_recordset(['book_balance', 'book_balance_available'])
        self.assertEqual(tank.book_balance, 12)
        self.assertFalse(self.env['mg.bunker.reading'].search([('tank_id', '=', tank.id)]))

    def test_binding_requires_dual_authorization_and_is_fixed(self):
        tank = self._tank()
        with self.assertRaises(AccessError):
            tank.with_user(self.stock_user).write({'inventory_location_id': self.tank_location.id})
        tank.write({'inventory_location_id': self.tank_location.id})
        with self.assertRaises(ValidationError):
            tank.write({'inventory_location_id': self.secondary.id})
        with self.assertRaises(ValidationError):
            tank.write({'inventory_location_id': False})
        with self.assertRaises(AccessError):
            tank.with_user(self.logistics_user).read(['book_balance'])
        self.assertEqual(tank.with_user(self.stock_user).book_balance, 0)

    def test_binding_rejects_company_mismatch_and_archived_location(self):
        other = self.env['res.company'].create({'name': 'External stock company'})
        location = self.env['stock.location'].create({'name': 'Other stock', 'usage': 'internal', 'company_id': other.id})
        tank = self._tank()
        with self.assertRaises(UserError), self.cr.savepoint():
            tank.sudo().write({'inventory_location_id': location.id})
        self.secondary.active = False
        with self.assertRaises(ValidationError), self.cr.savepoint():
            tank.write({'inventory_location_id': self.secondary.id})
