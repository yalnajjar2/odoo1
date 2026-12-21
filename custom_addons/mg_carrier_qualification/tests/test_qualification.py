from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSeaProviderQualification(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.company = e.company
        cls.other = e['res.company'].create({'name': 'Synthetic Independent Port Company'})
        cls.writer = new_test_user(e, login='qualification_writer', groups='mg_logistics_core.group_logistics_user')
        cls.manager = new_test_user(e, login='qualification_manager', groups='mg_logistics_core.group_logistics_manager')
        cls.other_manager = new_test_user(
            e, login='qualification_elsewhere', groups='mg_logistics_core.group_logistics_manager',
            company_id=cls.other.id, company_ids=[(6, 0, cls.other.ids)])
        cls.origin, cls.destination = e['mg.location'].create([
            {'name': name, 'code': name, 'kind': 'port', 'country_id': e.ref('base.ye').id}
            for name in ('QUAL-LOAD', 'QUAL-DISCHARGE')
        ])
        cls.partner = e['res.partner'].create({'name': 'Synthetic marine provider'})
        cls.today = fields.Date.today()
        cls.model = e['mg.sea.provider.qualification']

    def _vals(self, **overrides):
        return dict({
            'partner_id': self.partner.id, 'origin_id': self.origin.id, 'destination_id': self.destination.id,
            'role': 'ocean_line', 'valid_from': self.today, 'valid_until': self.today + timedelta(days=5),
            'insurance_until': self.today + timedelta(days=5), 'reference': 'QUAL-V1',
            'insurance_reference': 'SYNTH-INS', 'operational_reference': 'SYNTH-OPER',
        }, **overrides)

    def _new(self, **overrides):
        return self.model.with_user(self.writer).create(self._vals(**overrides))

    def _approve(self, row):
        row.with_user(self.manager).action_approve()
        return row

    def _check(self, **overrides):
        return self.model.with_user(self.writer)._require_eligible(**dict({
            'company': self.company.with_user(self.writer), 'partner': self.partner.with_user(self.writer),
            'role': 'ocean_line', 'origin': self.origin.with_user(self.writer),
            'destination': self.destination.with_user(self.writer), 'service_date': self.today,
        }, **overrides))

    def test_multiple_roles_on_same_contact_without_backflow_or_expiry(self):
        ocean = self._approve(self._new())
        booking = self._approve(self._new(role='booking', reference='QUAL-BOOK'))
        self.assertEqual(self._check(), ocean)
        self.assertEqual(self._check(role='booking'), booking)
        self.assertEqual(ocean.partner_id, booking.partner_id)
        for extra in (
            {'role': 'forwarder'},
            {'origin': self.destination.with_user(self.writer), 'destination': self.origin.with_user(self.writer)},
            {'service_date': self.today + timedelta(days=6)},
        ):
            with self.assertRaises(ValidationError):
                self._check(**extra)

    def test_separation_state_bypass_and_immutable_revocation(self):
        with self.assertRaises(AccessError):
            self._new(state='approved')
        with self.assertRaises(AccessError):
            self.model.with_user(self.writer).with_context(default_state='approved').create(self._vals())
        row = self._new()
        with self.assertRaises(AccessError):
            row.action_approve()
        owned = self.model.with_user(self.manager).create(self._vals(reference='OWN'))
        with self.assertRaises(AccessError):
            owned.action_approve()
        self._approve(row)
        with self.assertRaises(AccessError):
            row.with_user(self.manager).write({'valid_until': self.today})
        row.with_user(self.manager).action_revoke()
        self.assertEqual(row.approved_by_id, self.manager)
        self.assertEqual(row.revoked_by_id, self.manager)
        with self.assertRaises(ValidationError):
            self._check()
        with self.assertRaises(AccessError):
            row.with_user(self.manager).unlink()

    def test_company_isolation_and_conflicting_certificates_fail_closed(self):
        first = self._approve(self._new())
        second = self._approve(self._new(reference='QUAL-V2'))
        with self.assertRaises(ValidationError):
            self._check()
        second.with_user(self.manager).action_revoke()
        self.assertEqual(self._check(), first)
        self.assertFalse(self.model.with_user(self.other_manager).search([('id', '=', first.id)]))
        with self.assertRaises(AccessError):
            first.with_user(self.other_manager).action_revoke()

    def test_no_expired_approval_or_nonport_scope(self):
        old = self._new(valid_from=self.today - timedelta(days=2), valid_until=self.today - timedelta(days=1))
        with self.assertRaises(ValidationError):
            self._approve(old)
        city = self.env['mg.location'].create({
            'name': 'Synthetic city', 'code': 'QUAL-CITY', 'kind': 'city', 'country_id': self.env.ref('base.ye').id,
        })
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._new(destination_id=city.id)
