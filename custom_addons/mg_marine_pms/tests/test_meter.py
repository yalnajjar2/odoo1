from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'mg_pms_meter')
class TestMarineRunningMeter(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        vessel_type = cls.env['mg.vessel.type'].create({'name': 'Meter fixture', 'company_id': company.id})
        cls.ship, cls.other_ship = [cls.env['mg.vessel'].create({
            'name': x, 'code': x, 'company_id': company.id, 'vessel_type_id': vessel_type.id,
        }) for x in ('METER-01', 'METER-02')]
        cls.machine = cls.env['maintenance.equipment'].create({'name': 'Engine', 'mg_vessel_id': cls.ship.id})
        cls.other = cls.env['maintenance.equipment'].create({'name': 'Pump', 'mg_vessel_id': cls.other_ship.id})
        cls.meter = cls.env['mg.pms.meter.reading']
        cls.start = fields.Datetime.now() - timedelta(hours=3)

    def _reading(self, minutes, hour, ref, equipment=None):
        return self.meter.create({'equipment_id': (equipment or self.machine).id,
                                 'meter_minutes': minutes, 'source_reference': ref,
                                 'measured_at': self.start + timedelta(hours=hour)})

    def test_due_at_exact_threshold_without_creating_work(self):
        initial = self._reading(6000, 0, 'Engine log 01')
        self.assertEqual(self.machine.mg_pms_due_state, 'unconfigured')
        self.machine.write({'mg_pms_baseline_id': initial.id, 'mg_pms_interval_minutes': 120})
        self.assertEqual(self.machine.mg_pms_due_at_hours, 102.0)
        work = self.env['maintenance.request'].search_count([])
        self._reading(6119, 1, 'Engine log 02')
        self.assertEqual(self.machine.mg_pms_due_state, 'waiting')
        reading = self._reading(6120, 2, 'Engine log 03')
        self.assertEqual(self.machine.mg_pms_due_state, 'due')
        self.assertEqual(reading.hours_display, 102.0)
        self.assertEqual(self.env['maintenance.request'].search_count([]), work)

    def test_reject_duplicate_backdating_and_falling_counter(self):
        first = self._reading(100, 0, 'engine   log')
        for minutes, hour, ref in [(101, 1, ' Engine LOG '), (99, 1, 'new'),
                                   (102, 0, 'same instant'), (105, -1, 'backdate'),
                                   (106, 24, 'future')]:
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self._reading(minutes, hour, ref)
        later = self._reading(100, 1, 'stationary')
        self.assertEqual(later.meter_minutes, first.meter_minutes)
        self.assertEqual(self.meter.search_count([('equipment_id', '=', self.machine.id)]), 2)

    def test_lock_owner_preserve_evidence_and_reject_wrong_baseline(self):
        initial = self._reading(100, 0, 'engine')
        other = self._reading(100, 0, 'pump', self.other)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.machine.mg_pms_baseline_id = other
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.machine.mg_vessel_id = self.other_ship
        with self.assertRaises(AccessError):
            initial.write({'meter_minutes': 2})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            initial.unlink()
        self.assertEqual(initial.vessel_id, self.ship)
        self.assertEqual(initial.company_id, self.ship.company_id)

    def test_native_equipment_record_rules_apply_to_readings(self):
        viewer = new_test_user(self.env, login='marine_hours_viewer', groups='base.group_user',
                               context={'no_reset_password': True})
        one = self._reading(1, 0, 'native scope')
        two = self._reading(2, 0, 'other scope', self.other)
        self.machine.message_subscribe(partner_ids=viewer.partner_id.ids)
        visible = self.meter.with_user(viewer).search([('id', 'in', (one | two).ids)])
        self.assertEqual(visible.ids, one.ids)
        with self.assertRaises(AccessError):
            two.with_user(viewer).read(['meter_minutes'])
        with self.assertRaises(AccessError):
            self.meter.with_user(viewer).create({'equipment_id': self.machine.id,
                                                 'meter_minutes': 5, 'measured_at': self.start})
