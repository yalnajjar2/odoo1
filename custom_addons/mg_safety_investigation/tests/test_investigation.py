from datetime import timedelta

from psycopg2.errors import UniqueViolation

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSafetyInvestigation(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        other = cls.env['res.company'].create({'name': 'Synthetic outside safety company'})
        kind = cls.env['mg.vessel.type'].create({'name': 'Synthetic vessel class'})
        cls.ship, cls.other_ship = cls.env['mg.vessel'].create([
            {'name': 'Synthetic ' + code, 'code': code, 'vessel_type_id': kind.id}
            for code in ('INV1', 'INV2')
        ])
        user_env = cls.env(context=dict(cls.env.context, no_reset_password=True))

        def actor(login, role, c=company, extra='', **kwargs):
            return new_test_user(user_env, login=login, company_id=c.id,
                                 company_ids=[Command.set(c.ids)],
                                 groups='mg_logistics_core.group_logistics_user,' + role + extra, **kwargs)

        verifier = 'mg_safety_investigation.group_verifier'
        cls.reporter = actor('si_reporter', verifier)
        cls.recipient = actor('si_receiver', 'mg_marine_safety.group_safety_reviewer')
        cls.investigator = actor('si_investigator', verifier)
        cls.recorder = actor('si_recorder', verifier)
        cls.verifier = actor('si_verifier', verifier)
        cls.outside = actor('si_foreign', verifier, other)
        cls.restricted = actor('si_restricted', verifier,
                               extra=',mg_maritime_security.group_vessel_restricted',
                               mg_allowed_vessel_ids=[Command.set(cls.other_ship.ids)])
        cls.event = cls.env['mg.marine.safety.event'].with_user(cls.reporter).create({
            'vessel_id': cls.ship.id, 'name': 'Synthetic operational report', 'event_kind': 'near_miss',
            'occurred_at': fields.Datetime.now() - timedelta(hours=2), 'observation': 'Synthetic facts.',
        })

    def _file(self, actor=None, **vals):
        return self.env['mg.safety.investigation'].with_user(actor or self.investigator).create({
            'event_id': self.event.id, 'name': 'Synthetic review', 'findings': 'Synthetic findings',
            'contributing_factors': 'Synthetic factor', **vals,
        })

    def _action(self, case, actor=None, **vals):
        return self.env['mg.safety.corrective.action'].with_user(actor or self.recorder).create({
            'name': 'Synthetic action', 'investigation_id': case.id, 'implemented_at': fields.Datetime.now(),
            'evidence_ref': 'SI-001', 'implementation': 'Synthetic evidence', **vals,
        })

    def _ack(self):
        self.event.with_user(self.recipient).action_acknowledge()

    def test_full_flow_and_original_unchanged(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._file()
        self._ack()
        source_before = self.event.read(['name', 'state', 'observation', 'write_date'])
        case = self._file()
        action = self._action(case)
        for actor in (self.reporter, self.investigator, self.recorder):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                action.with_user(actor).action_verify_implementation()
        self.assertTrue(action.with_user(self.verifier).action_verify_implementation())
        stamp = action.verified_at
        self.assertTrue(action.with_user(self.verifier).action_verify_implementation())
        self.assertTrue(stamp)
        self.assertEqual(action.verified_at, stamp)
        self.assertEqual(action.verified_by_id, self.verifier)
        self.assertEqual(self.event.read(['name', 'state', 'observation', 'write_date']), source_before)

    def test_company_vessel_and_role_scope(self):
        self._ack()
        case = self._file()
        action = self._action(case)
        for actor in (self.outside, self.restricted):
            for row in (case, action):
                self.assertFalse(row.with_user(actor).search([('id', '=', row.id)]))
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    row.with_user(actor).read(['name'])
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                action.with_user(actor).action_verify_implementation()
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._file(actor)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            case.with_user(self.recipient).read(['findings'])

    def test_ref_integrity_and_protected_fields(self):
        self._ack()
        case = self._file()
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._file()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._action(case, implemented_at=self.event.occurred_at - timedelta(seconds=1))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._action(case, verified_by_id=self.verifier.id)
        action = self._action(case)
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._action(case, evidence_ref=' SI-001 ')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            action.with_user(self.verifier).write({'verified_by_id': self.verifier.id})
        for record in (action, case):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                record.sudo().unlink()

    def test_attachment_and_arabic_view(self):
        self._ack()
        case = self._file()
        action = self._action(case)
        for record in (case, action):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self.env['ir.attachment'].with_user(self.verifier).with_context(default_res_model=record._name).create({
                    'name': 'Synthetic attachment', 'res_id': record.id,
                })
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_safety_investigation')])._update_translations(filter_lang='ar_001')
        arch = action.with_user(self.verifier).with_context(lang='ar_001').get_view(
            self.env.ref('mg_safety_investigation.corrective_action_form').id, 'form')['arch']
        self.assertIn('التحقق من التنفيذ', arch)
