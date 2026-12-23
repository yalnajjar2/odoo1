from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged, new_test_user


@tagged('post_install', '-at_install')
class TestMarineEquipment(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        kind = cls.env['mg.vessel.type'].create({'name': 'PMS test'})
        cls.a, cls.b = cls.env['mg.vessel'].create([
            {'name': code, 'code': code, 'vessel_type_id': kind.id} for code in ('PMS-A', 'PMS-B')])
        cls.assets = cls.env['maintenance.equipment']
        cls.engine = cls.assets.create({'name': 'Engine', 'mg_vessel_id': cls.a.id})
        cls.pump = cls.assets.create({'name': 'Pump', 'mg_vessel_id': cls.a.id,
                                      'mg_parent_equipment_id': cls.engine.id})

    def test_hierarchy(self):
        self.assertEqual(self.engine.mg_component_ids, self.pump)
        with self.assertRaises(ValidationError):
            self.engine.write({'mg_parent_equipment_id': self.pump.id})
        self.pump.active = False
        with self.assertRaises(ValidationError):
            self.engine.write({'mg_vessel_id': self.b.id})

    def test_cross_ship(self):
        with self.assertRaises(ValidationError):
            self.pump.write({'mg_vessel_id': self.b.id})
        with self.assertRaises(ValidationError):
            self.assets.create({'name': 'Office', 'mg_parent_equipment_id': self.engine.id})
        self.assertFalse(self.assets.create({'name': 'Office'}).mg_vessel_id)

    def test_excluded_parent(self):
        user = new_test_user(self.env, login='marine_pms_test',
            groups='mg_maritime_security.group_vessel_restricted,mg_logistics_core.group_logistics_manager,maintenance.group_equipment_manager',
            mg_allowed_vessel_ids=[Command.set(self.b.ids)])
        with self.assertRaises(AccessError):
            self.assets.with_user(user).create({'name': 'Hidden', 'mg_vessel_id': self.b.id,
                                                'mg_parent_equipment_id': self.engine.id})
