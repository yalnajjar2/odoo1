from datetime import timedelta

from psycopg2.errors import UniqueViolation

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestCrewQualification(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Qualification foreign fixture'})
        cls.seafarer = cls.env['hr.employee'].create({
            'name': 'Synthetic seafarer', 'company_id': cls.company.id,
        })
        cls.foreign = cls.env['hr.employee'].create({
            'name': 'Synthetic foreign seafarer', 'company_id': cls.other.id,
        })

        def actor(login, groups, company=cls.company):
            return new_test_user(cls.env['res.users'].with_context(no_reset_password=True).env, login=login, groups=groups,
                                 company_id=company.id, company_ids=[Command.set(company.ids)])

        cls.registrar = actor('qual_registrar', 'hr.group_hr_user,mg_crew.group_qualification_registrar')
        cls.reviewer = actor('qual_reviewer', 'hr.group_hr_user,mg_crew.group_qualification_reviewer')
        cls.no_hr = actor('qual_no_hr', 'mg_crew.group_qualification_reviewer')
        cls.hr_only = actor('qual_hr_only', 'hr.group_hr_manager')
        cls.foreign_registrar = actor('qual_foreign', 'hr.group_hr_user,mg_crew.group_qualification_registrar', cls.other)
        cls.restricted = actor('qual_vessel_scope', 'hr.group_hr_user,mg_crew.group_qualification_reviewer,'
                               'mg_logistics_core.group_logistics_manager,mg_maritime_security.group_vessel_restricted')
        cls.model = cls.env['mg.crew.qualification']

    def _as(self, record, user):
        return record.with_user(user).with_context(allowed_company_ids=user.company_ids.ids)

    def _values(self, **updates):
        today = fields.Date.today()
        return dict({
            'employee_id': self.seafarer.id, 'company_id': self.company.id, 'name': 'Deck skills',
            'issuer': 'Training organization', 'evidence_ref': 'DECK-FIXTURE-07',
            'valid_from': today - timedelta(days=1), 'valid_until': today + timedelta(days=2),
        }, **updates)

    def _draft(self, **updates):
        return self._as(self.model, self.registrar).create(self._values(**updates))

    def test_review_is_independent_immutable_and_audited(self):
        row = self._draft()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.action_review_evidence()
        review = self._as(row, self.reviewer)
        review.action_review_evidence()
        self.assertEqual((review.state, review.reviewer_id), ('reviewed', self.reviewer))
        self.assertTrue(review.reviewed_at)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            review.action_review_evidence()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            review.issuer = 'Unauthorized rewrite'
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.action_void_evidence()
        review.action_void_evidence()
        self.assertEqual((review.state, review.voided_by_id, review.reviewer_id),
                         ('void', self.reviewer, self.reviewer))
        self.assertTrue(review.voided_at)
        trail = self.env['mg.audit.event'].search([('res_model', '=', row._name), ('res_id', '=', row.id)])
        self.assertCountEqual(trail.mapped('event'), ['crew_qualification_reviewed', 'crew_qualification_voided'])
        self.assertEqual(trail.actor_id, self.reviewer)
        self.assertFalse(any(trail.mapped('detail')))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.sudo().unlink()

    def test_no_self_review_or_reviewer_who_edited_draft(self):
        model = self._as(self.model, self.reviewer)
        own = model.create(self._values(evidence_ref='SELF-REVIEW-CHECK'))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            own.action_review_evidence()
        row = self._as(self._draft(), self.reviewer)
        row.issuer = 'Edited by reviewer'
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.action_review_evidence()
        self.assertEqual(row.state, 'draft')

    def test_forged_defaults_and_direct_writes_are_rejected(self):
        model = self._as(self.model, self.registrar)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            model.with_context(default_state='reviewed').create(self._values())
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            model.create(self._values(reviewer_id=self.reviewer.id))
        row = self._draft()
        for values in [{'state': 'reviewed'}, {'draft_editor_id': self.reviewer.id},
                       {'create_uid': self.reviewer.id}, {'employee_id': self.seafarer.id},
                       {'company_id': self.company.id}]:
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.write(values)
        self.assertEqual(row.state, 'draft')

    def test_company_hr_and_vessel_restrictions_intersect(self):
        row = self._draft()
        for member in [self.no_hr, self.hr_only, self.foreign_registrar, self.restricted]:
            model = self._as(self.model, member)
            try:
                observed = model.search([('id', '=', row.id)])
            except AccessError:
                observed = model.browse()
            self.assertFalse(observed)
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._as(row, member).read(['evidence_ref'])
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._as(row, member).action_review_evidence()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._draft(employee_id=self.foreign.id)
        self.assertIn('DECK-FIXTURE', self._as(row, self.reviewer).evidence_ref)

    def test_employee_company_change_does_not_reassign_private_evidence(self):
        row = self._draft()
        self.seafarer.company_id = self.other
        self.assertEqual(row.sudo().company_id, self.company)
        self.assertFalse(self._as(self.model, self.registrar).search([('id', '=', row.id)]))
        self.assertFalse(self._as(self.model, self.foreign_registrar).search([('id', '=', row.id)]))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._as(row, self.reviewer).action_review_evidence()

    def test_validity_dates_duplicates_and_renewals(self):
        today = fields.Date.today()
        badge = self._draft(evidence_ref='  DECK-FIXTURE-07 ')
        self.assertEqual((badge.evidence_ref, badge.validity), ('DECK-FIXTURE-07', 'current'))
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._draft()
            self.env.flush_all()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._draft(evidence_ref='REVERSED', valid_from=today, valid_until=today - timedelta(days=1))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._draft(evidence_ref='  ')
        renewed = self._draft(valid_from=today + timedelta(days=3), valid_until=today + timedelta(days=10))
        expired = self._draft(evidence_ref='OLD-FIXTURE', valid_from=today - timedelta(days=5),
                              valid_until=today - timedelta(days=1))
        self.assertEqual(renewed.validity, 'future')
        self.assertEqual(expired.validity, 'expired')
        last_day = self._draft(evidence_ref='LAST-DAY', valid_from=today, valid_until=today)
        self.assertEqual(last_day.validity, 'current')

    def test_private_record_is_reference_only_and_arabic(self):
        row = self._draft()
        attachments = self.env['ir.attachment'].with_user(self.registrar)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            attachments.with_context(default_res_model=row._name, default_res_id=row.id).create({'name': 'fixture'})
        placeholder = attachments.create({'name': 'unrelated fixture'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            placeholder.write({'res_model': row._name, 'res_id': row.id})
        self.assertFalse(placeholder.res_model)
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_crew')])._update_translations(filter_lang='ar_001')
        ar = self._as(row, self.reviewer).with_context(lang='ar_001')
        self.assertEqual(ar.fields_get(['evidence_ref'])['evidence_ref']['string'], 'مرجع إثبات المؤهل المهني')
        self.assertEqual(ar.fields_get(['state'])['state']['string'], 'الحالة')
        view = ar.get_view(self.env.ref('mg_crew.crew_qualification_form').id, 'form')['arch']
        self.assertIn('توثيق مراجعة الإثبات', view)

        self.assertIn('السريان بحسب التاريخ منفصل عن مراجعة الإثبات', view)
        self.assertIn('مرجع المؤهل المهني', view)
        list_id = self.env.ref('mg_crew.crew_qualification_list').id
        for lang, review, validity in (
            ('ar_001', 'حالة مراجعة الإثبات', 'السريان بحسب التاريخ'),
            ('en_US', 'Evidence review status', 'Validity by date'),
        ):
            result = self._as(row, self.registrar).with_context(lang=lang).get_view(list_id, 'list')['arch']
            self.assertIn(review, result)
            self.assertIn(validity, result)
