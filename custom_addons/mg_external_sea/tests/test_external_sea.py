from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.tests.common import new_test_user


@tagged('post_install', '-at_install')
class TestExternalSea(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cls.writer = new_test_user(cls.env, login='sea_writer', groups='mg_logistics_core.group_logistics_user',
                                   company_id=company.id, company_ids=[(6, 0, company.ids)])
        cls.manager = new_test_user(cls.env, login='sea_manager', groups='mg_logistics_core.group_logistics_manager',
                                    company_id=company.id, company_ids=[(6, 0, company.ids)])
        cls.other = cls.env['res.company'].create({'name': 'Independent synthetic company'})
        cls.other_manager = new_test_user(cls.env, login='other_sea_manager',
                                          groups='mg_logistics_core.group_logistics_manager',
                                          company_id=cls.other.id, company_ids=[(6, 0, cls.other.ids)])
        cls.partner = cls.env['res.partner'].create({'name': 'Synthetic booking provider'})
        cls.line = cls.env['res.partner'].create({'name': 'Synthetic ocean line'})
        cls.origin, cls.destination = cls.env['mg.location'].create([
            {'name': 'Port A', 'code': 'EXTERNAL-A', 'country_id': cls.env.ref('base.my').id},
            {'name': 'Port B', 'code': 'EXTERNAL-B', 'country_id': cls.env.ref('base.tr').id},
        ])
        cls.shipment = cls.env['mg.shipment'].create({
            'partner_id': cls.partner.id, 'origin_id': cls.origin.id, 'destination_id': cls.destination.id,
        })
        cls.leg = cls._make_leg(cls.shipment, 'sea')
        cls.model = cls.env['mg.external.sea.revision']

    @classmethod
    def _make_leg(cls, shipment, mode, start=None, end=None):
        return cls.env['mg.shipment.leg'].with_user(cls.writer).create({
            'shipment_id': shipment.id, 'mode': mode, 'name': 'Synthetic leg',
            'origin_id': (start or cls.origin).id, 'destination_id': (end or cls.destination).id,
        })

    def _new(self, **additional):
        values = {'shipment_id': self.shipment.id, 'leg_id': self.leg.id, 'booking_ref': 'BK-001',
                  'booking_provider_id': self.partner.id}
        return self.model.with_user(self.writer).create(dict(values, **additional))

    def _file(self, row):
        return row.with_user(self.manager).action_file()

    def _shipped(self, name='External ship A', voyage='VOY-A', **additional):
        vals = {'event_kind': 'shipped', 'vessel_name': name, 'voyage_ref': voyage,
                'shipping_line_id': self.line.id, 'departed_at': fields.Datetime.now()}
        return self._new(**dict(vals, **additional))

    def test_booking_shipped_and_amendment_preserve_history_without_stock_actions(self):
        counts = {key: self.env[key].search_count([]) for key in
                  ['stock.picking', 'purchase.order', 'sale.order', 'mg.transport.trip'] if key in self.env}
        booking = self._new()
        self.assertFalse(booking.vessel_name)
        self._file(booking)
        shipped = self._shipped(reason='First proof of departure')
        self._file(shipped)
        changed = self._shipped(name='External ship B', voyage='VOY-B', reason='Correct voyage document')
        self._file(changed)
        self.assertEqual(changed.previous_id, shipped)
        self.assertEqual((shipped.vessel_name, shipped.voyage_ref), ('External ship A', 'VOY-A'))
        self.assertEqual(changed.shipment_id, booking.shipment_id)
        self.assertEqual(shipped.revision, 2)
        self.line.name = 'Renamed line'
        self.assertEqual(changed.shipping_line_label, 'Synthetic ocean line')
        self.assertEqual(counts, {key: self.env[key].search_count([]) for key in counts})
        self.assertEqual(self.shipment.state, 'draft')

    def test_shipped_requires_verified_identity_and_actual_departure(self):
        missing = self._shipped(voyage=' ')
        with self.assertRaises(ValidationError):
            self._file(missing)
        missing.write({'voyage_ref': 'VOY-1', 'departed_at': False})
        with self.assertRaises(ValidationError):
            self._file(missing)
        missing.write({'departed_at': fields.Datetime.now()})
        self.assertTrue(self._file(missing))

    def test_draft_conflict_immutable_state_and_independent_manager(self):
        draft = self._new()
        with self.assertRaises(UserError):
            self._new()
        with self.assertRaises(AccessError):
            draft.write({'create_uid': self.manager.id})
        with self.assertRaises(AccessError):
            draft.action_file()
        draft.with_user(self.manager).write({'booking_ref': 'Manager-edited'})
        with self.assertRaises(AccessError):
            self._file(draft)
        manager_two = new_test_user(self.env, login='second_sea_manager',
                                    groups='mg_logistics_core.group_logistics_manager')
        self.assertTrue(draft.with_user(manager_two).action_file())
        with self.assertRaises(AccessError):
            draft.with_user(manager_two).write({'booking_ref': 'late edit'})
        with self.assertRaises(AccessError):
            draft.with_user(manager_two).unlink()
        with self.assertRaises(UserError):
            self.leg.write({'mode': 'road'})
        with self.assertRaises(AccessError):
            self._new(status='filed')
        with self.assertRaises(AccessError):
            self.model.with_user(self.writer).with_context(default_status='filed').create({
                'shipment_id': self.shipment.id, 'leg_id': self.leg.id, 'booking_ref': 'BK-002',
                'booking_provider_id': self.partner.id,
            })

    def test_company_and_leg_scope(self):
        road = self._make_leg(self.shipment, 'road')
        with self.assertRaises(ValidationError):
            self._new(leg_id=road.id)
        draft = self._new()
        self.assertFalse(self.model.with_user(self.other_manager).search([('id', '=', draft.id)]))
        with self.assertRaises(AccessError):
            draft.with_user(self.other_manager).action_file()

    def test_transshipment_keeps_one_parent_and_separate_leg_history(self):
        first = self._shipped()
        self._file(first)
        second_leg = self._make_leg(self.shipment, 'sea', start=self.destination, end=self.origin)
        second = self._shipped(leg_id=second_leg.id, name='External ship C', voyage='VOY-C')
        self._file(second)
        self.assertEqual(second.revision, 1)
        self.assertFalse(second.previous_id)
        self.assertEqual(first.shipment_id, second.shipment_id)
        self.assertEqual(len(self.shipment.mg_external_sea_ids), 2)

    def test_revision_reason_and_no_regression_from_shipped(self):
        shipment = self._shipped()
        self._file(shipment)
        revision = self._new()
        with self.assertRaises(ValidationError):
            self._file(revision)
        revision.write({'reason': 'Attempting regression'})
        with self.assertRaises(ValidationError):
            self._file(revision)
