from datetime import timedelta

from psycopg2.errors import UniqueViolation

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestEffectivenessReview(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.model = cls.env['mg.safety.effectiveness.review']
        cls.company = cls.env.company
        foreign = cls.env['res.company'].create({'name': 'Synthetic outside effectiveness company'})
        kind = cls.env['mg.vessel.type'].create({'name': 'Synthetic effectiveness class'})
        ship, other_ship = cls.env['mg.vessel'].create([
            {'name': 'Synthetic ' + code, 'code': code, 'vessel_type_id': kind.id}
            for code in ('EFF1', 'EFF2')
        ])
        user_env = cls.env(context=dict(cls.env.context, no_reset_password=True))
        reviewer = 'mg_safety_effectiveness.group_effectiveness_reviewer'
        verifier = 'mg_safety_investigation.group_verifier'
        investigator = 'mg_safety_investigation.group_investigator'
        logistics = 'mg_logistics_core.group_logistics_user'

        def actor(login, groups, company=cls.company, **kwargs):
            return new_test_user(user_env, login=login,
                                 groups=','.join([logistics, *groups]), company_id=company.id,
                                 company_ids=[Command.set(company.ids)], **kwargs)

        cls.reporter, cls.investigator, cls.recorder, cls.verifier = [
            actor('eff_' + x, [reviewer, verifier]) for x in ('reporter', 'investigator', 'recorder', 'verifier')
        ]
        recipient = actor('eff_recipient', ['mg_marine_safety.group_safety_reviewer'])
        cls.assessor = actor('eff_assessor', [reviewer, investigator])
        cls.without_role = actor('eff_no_role', [investigator])
        cls.outside = actor('eff_outside', [reviewer, investigator], foreign)
        cls.limited = actor('eff_limited', [reviewer, investigator, 'mg_maritime_security.group_vessel_restricted'],
                            mg_allowed_vessel_ids=[Command.set(other_ship.ids)])
        cls.event = cls.env['mg.marine.safety.event'].with_user(cls.reporter).create({
            'vessel_id': ship.id, 'name': 'Synthetic event', 'event_kind': 'incident',
            'occurred_at': fields.Datetime.now() - timedelta(hours=1), 'observation': 'Synthetic facts.',
        })
        cls.event.with_user(recipient).action_acknowledge()
        cls.case = cls.env['mg.safety.investigation'].with_user(cls.investigator).create({
            'event_id': cls.event.id, 'name': 'Synthetic case',
            'findings': 'Synthetic findings', 'contributing_factors': 'Synthetic factors',
        })
        cls.action = cls.env['mg.safety.corrective.action'].with_user(cls.recorder).create({
            'investigation_id': cls.case.id, 'name': 'Synthetic corrective action',
            'implemented_at': fields.Datetime.now(), 'evidence_ref': 'SYN-IMPL', 'implementation': 'Synthetic facts.',
        })

    def _file(self, actor=None, **overrides):
        return self.model.with_user(actor or self.assessor).create({
            'action_id': self.action.id, 'observed_at': fields.Datetime.now(),
            'evidence_ref': 'SYN-OBS', 'outcome': 'effective', 'observation': 'Synthetic evidence.',
            **overrides,
        })

    def test_unverified_invalid_time_and_independent_review(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._file()
        self.action.with_user(self.verifier).action_verify_implementation()
        for actor in (self.reporter, self.investigator, self.recorder, self.verifier, self.without_role):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._file(actor)
        for stamp in (self.action.verified_at - timedelta(seconds=1),
                      fields.Datetime.now() + timedelta(seconds=30)):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self._file(observed_at=stamp)
        review = self._file()
        self.assertEqual(review.create_uid, self.assessor)
        self.assertEqual(review.company_id, self.company)

    def test_append_only_outcomes_and_no_source_mutation(self):
        self.action.with_user(self.verifier).action_verify_implementation()
        fields_to_check = ('write_date', 'write_uid')
        sources = (self.event, self.case, self.action)
        originals = [rec.read(list(fields_to_check)) for rec in sources]
        first = self._file(outcome='inconclusive')
        second = self._file(evidence_ref='SYN-LATER', outcome='ineffective')
        self.assertEqual((first.outcome, second.outcome), ('inconclusive', 'ineffective'))
        self.assertEqual(self.event.state, 'acknowledged')
        self.assertEqual([rec.read(list(fields_to_check)) for rec in sources], originals)
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._file(evidence_ref=' SYN-OBS ')
        for method in (lambda: first.sudo().write({'outcome': 'effective'}),
                       first.sudo().unlink, first.sudo().copy):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                method()

    def test_company_vessel_scope_and_direct_guard(self):
        self.action.with_user(self.verifier).action_verify_implementation()
        review = self._file()
        for actor in (self.outside, self.limited):
            self.assertFalse(review.with_user(actor).search([('id', '=', review.id)]))
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                review.with_user(actor).read(['observation'])
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._file(actor)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(create_uid=self.verifier.id)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.model.with_user(self.assessor).with_context(default_create_uid=self.verifier.id).create({})

    def test_private_attachments_and_arabic(self):
        self.action.with_user(self.verifier).action_verify_implementation()
        review = self._file()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.env['ir.attachment'].with_user(self.assessor).with_context(default_res_model=review._name).create({
                'name': 'Synthetic evidence file', 'res_id': review.id,
            })
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_safety_effectiveness')])._update_translations(filter_lang='ar_001')
        view = review.with_context(lang='ar_001').get_view(self.env.ref('mg_safety_effectiveness.review_form').id, 'form')
        self.assertIn('لا تُغلق الملاحظة التحقيق', view['arch'])
