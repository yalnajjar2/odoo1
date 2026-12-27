from psycopg2.errors import CheckViolation, UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestMarineInsuranceEditions(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        main = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Synthetic insurance company'})
        kind, other_kind = cls.env['mg.vessel.type'].create([
            {'name': 'Synthetic class', 'company_id': c.id} for c in (main, cls.other)
        ])
        cls.ship, cls.hidden, cls.foreign = cls.env['mg.vessel'].create([
            {'name': 'Synthetic ship ' + code, 'code': code, 'company_id': c.id, 'vessel_type_id': k.id}
            for code, c, k in (('IR1', main, kind), ('IR2', main, kind), ('IR3', cls.other, other_kind))
        ])
        cls.issuer = cls.env['res.partner'].create({'name': 'Synthetic insurer'})
        env = cls.env(context=dict(cls.env.context, no_reset_password=True))
        logistics = 'mg_logistics_core.group_logistics_user'
        filer = 'mg_marine_insurance_register.group_filer'
        reviewer = 'mg_marine_insurance_register.group_reviewer'

        def actor(name, groups, company=main, **extra):
            return new_test_user(env, login='insurance_' + name, company_id=company.id,
                                 company_ids=[Command.set(company.ids)], groups=','.join(groups), **extra)

        cls.editor = actor('editor', [logistics, reviewer])
        cls.reviewer = actor('reviewer', [logistics, reviewer])
        cls.filer = actor('filer', [logistics, filer])
        cls.limited = actor('limited', [logistics, reviewer, 'mg_maritime_security.group_vessel_restricted'],
                            mg_allowed_vessel_ids=[Command.set(cls.hidden.ids)])
        cls.outside = actor('outside', [logistics, reviewer], cls.other)
        cls.no_role = actor('no_role', [logistics])
        cls.no_logistics = actor('no_logistics', [filer])
        cls.editions = cls.env['mg.marine.insurance.edition']

    def _values(self, **kw):
        return {
            'vessel_id': self.ship.id, 'issuer_id': self.issuer.id, 'document_ref': 'NR-01', 'edition': 'E1',
            'source_reference': 'Synthetic archive index A1', 'stated_start': '2026-01-01',
            'stated_end': '2026-12-31', **kw,
        }

    def _file(self, user=None, **kw):
        return self.editions.with_user(user or self.editor).create(self._values(**kw))

    def test_internal_review_is_independent_and_repeat_safe(self):
        before = self.ship.read(['operational_state', 'write_date'])
        row = self._file()
        for actor in (self.editor, self.filer, self.limited):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.with_user(actor).action_record_reference_review()
        self.assertTrue(row.with_user(self.reviewer).action_record_reference_review())
        when = row.reviewed_at
        self.assertTrue(row.with_user(self.reviewer).action_record_reference_review())
        self.assertEqual((row.state, row.reviewed_by_id, row.reviewed_at), ('reviewed', self.reviewer, when))
        self.assertEqual(self.ship.read(['operational_state', 'write_date']), before)

    def test_retained_editions_and_stated_dates(self):
        row = self._file()
        self.issuer.name = 'Renamed synthetic insurer'
        second = self._file(edition='E2')
        self.assertEqual((row.issuer_label, second.issuer_label), ('Synthetic insurer', 'Renamed synthetic insurer'))
        self.assertEqual(row.edition, 'E1')
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._file(edition=' E1 ')
        with self.assertRaises(CheckViolation), self.env.cr.savepoint():
            self._file(edition='E3', stated_end='2025-01-01')
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._file(edition='E3', source_reference='  ')
        self.assertEqual(self._file(edition='E3', stated_end=False).state, 'filed')

    def test_company_vessel_and_role_boundaries(self):
        row = self._file()
        other = self._file(vessel_id=self.hidden.id)
        self.assertEqual(other.with_user(self.limited).edition, 'E1')
        for user in (self.outside, self.limited, self.no_logistics, self.no_role):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.with_user(user).read(['source_reference'])
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._file(user)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(company_id=self.other.id, vessel_id=self.foreign.id)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(vessel_id=self.foreign.id)
        self.assertFalse(self.editions.with_user(self.limited).search([('id', '=', row.id)]))

    def test_direct_and_context_writes_cannot_fabricate_review(self):
        for vals in ({'state': 'reviewed'}, {'reviewed_by_id': self.reviewer.id}, {'issuer_label': 'Fake label'}):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._file(**vals)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.editions.with_user(self.editor).with_context(default_state='reviewed').create(self._values())
        row = self._file()
        for operation in (lambda: row.with_user(self.reviewer).write({'state': 'reviewed'}),
                          lambda: row.sudo().write({'edition': 'Changed'}),
                          lambda: row.sudo().copy(), lambda: row.sudo().unlink()):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                operation()

    def test_private_archive_boundary_and_arabic_warning(self):
        row = self._file()
        files = self.env['ir.attachment'].with_user(self.editor)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            files.with_context(default_res_model=row._name).create({'name': 'Synthetic file', 'res_id': row.id})
        attachment = files.create({'name': 'Synthetic staging file'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            attachment.write({'res_model': row._name, 'res_id': row.id})
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_marine_insurance_register'),
        ])._update_translations(filter_lang='ar_001')
        view = row.with_context(lang='ar_001').get_view(
            self.env.ref('mg_marine_insurance_register.edition_form').id, 'form')
        self.assertIn('لا يثبت قيد المرجع أو مراجعته وجود تغطية تأمينية', view['arch'])

    def test_bilingual_register_labels_separate_facts_from_review_status(self):
        row = self._file()
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_marine_insurance_register'),
        ])._update_translations(filter_lang='ar_001')
        for view_xmlid, view_type, source, translation in [('edition_list', 'list', 'Document reference review', 'مراجعة مرجع الوثيقة'), ('edition_form', 'form', 'Document identity and source', 'بيانات الوثيقة ومصدرها'), ('edition_form', 'form', 'Issued date and stated policy period', 'تاريخ الإصدار ومدة التأمين الواردة في الوثيقة'), ('edition_form', 'form', 'Reference review record', 'سجل مراجعة المرجع')]:
            view = self.env.ref('mg_marine_insurance_register.' + view_xmlid)
            for lang, expected in (('en_US', source), ('ar_001', translation)):
                arch = row.with_user(self.editor).with_context(lang=lang).get_view(view.id, view_type)['arch']
                self.assertIn(expected, arch)
