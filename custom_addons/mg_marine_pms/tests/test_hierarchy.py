from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install', 'mg_pms_hierarchy')
class TestMarineEquipmentHierarchy(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        c = cls.env.company
        t = cls.env['mg.vessel.type'].create({'name': 'Hierarchy fixture', 'company_id': c.id})
        cls.ship, cls.other_ship = [cls.env['mg.vessel'].create({
            'name': k, 'code': k, 'vessel_type_id': t.id, 'company_id': c.id,
        }) for k in ('PMS-HIER-01', 'PMS-HIER-02')]
        cls.equipment = cls.env['maintenance.equipment']
        cls.engine = cls.equipment.create({'name': 'Engine', 'mg_vessel_id': cls.ship.id})
        cls.pump = cls.equipment.create({'name': 'Pump', 'mg_vessel_id': cls.ship.id})

    def test_existing_native_relationship_and_no_copy(self):
        self.pump.mg_pms_parent_id = self.engine
        seal = self.equipment.create({
            'name': 'Seal', 'mg_vessel_id': self.ship.id, 'mg_pms_parent_id': self.pump.id,
        })
        self.assertEqual(self.engine.mg_pms_child_ids, self.pump)
        self.assertEqual(self.pump.mg_pms_child_ids, seal)
        self.assertFalse(self.pump.copy().mg_pms_parent_id)
        self.assertGreater(self.engine.mg_pms_tree_revision, 0)

    def test_cycle_self_and_multiple_parent_update_rejected(self):
        self.pump.mg_pms_parent_id = self.engine
        for record, parent in [(self.engine, self.pump), (self.engine, self.engine),
                               (self.engine | self.pump, self.pump)]:
            with self.assertRaises(ValidationError), self.cr.savepoint():
                record.write({'mg_pms_parent_id': parent.id})
        self.assertFalse(self.engine.mg_pms_parent_id)

    def test_other_vessel_and_linked_historical_equipment(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.equipment.create({'name': 'Wrong ship', 'mg_vessel_id': self.other_ship.id,
                                   'mg_pms_parent_id': self.engine.id})
        self.pump.mg_pms_parent_id = self.engine
        self.pump.active = False
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.engine.mg_vessel_id = self.other_ship
        self.pump.mg_pms_parent_id = False
        self.engine.mg_vessel_id = self.other_ship
        self.assertEqual(self.engine.mg_vessel_id, self.other_ship)

    def test_reject_forged_revision_or_inverse_relationship(self):
        for vals in [{'mg_pms_tree_revision': 3}, {'mg_pms_child_ids': [(4, self.pump.id)]}]:
            with self.assertRaises(AccessError):
                self.engine.write(vals)

    def test_other_company_is_rejected(self):
        company = self.env['res.company'].create({'name': 'PMS hierarchy second company'})
        vessel_type = self.env['mg.vessel.type'].create({'name': 'Other company type', 'company_id': company.id})
        vessel = self.env['mg.vessel'].create({'name': 'Other company ship', 'code': 'PMS-HIER-03',
                                               'company_id': company.id, 'vessel_type_id': vessel_type.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.equipment.create({'name': 'Wrong company asset', 'company_id': company.id,
                                   'mg_vessel_id': vessel.id, 'mg_pms_parent_id': self.engine.id})
