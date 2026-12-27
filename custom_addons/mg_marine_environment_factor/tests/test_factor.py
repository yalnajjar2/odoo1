from psycopg2.errors import CheckViolation, UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestMarineEnvironmentalFactors(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        main = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Synthetic environmental company'})
        actors = cls.env(context=dict(cls.env.context, no_reset_password=True))
        logistics = 'mg_logistics_core.group_logistics_user'
        filer = 'mg_marine_environment_factor.group_filer'
        reviewer = 'mg_marine_environment_factor.group_reviewer'

        def actor(name, groups, company=main):
            return new_test_user(actors, login='environmental_' + name, company_id=company.id,
                                 company_ids=[Command.set(company.ids)], groups=','.join(groups))

        cls.editor = actor('editor', [logistics, reviewer])
        cls.reviewer = actor('reviewer', [logistics, reviewer])
        cls.filer = actor('filer', [logistics, filer])
        cls.foreign = actor('foreign', [logistics, reviewer], cls.other)
        cls.no_role = actor('no_role', [logistics])
        cls.no_logistics = actor('no_logistics', [filer])
        cls.kg = cls.env.ref('uom.product_uom_kgm')
        cls.unit = cls.env.ref('uom.product_uom_unit')
        cls.product = cls.env['product.product'].create({'name': 'Synthetic source fuel product', 'uom_id': cls.kg.id})
        cls.factors = cls.env['mg.marine.environment.factor']

    def _values(self, **kw):
        return {
            'code': 'DEMO-FACTOR', 'edition': 'E1', 'indicator': 'Synthetic indicator',
            'source_reference': 'Synthetic citation section one', 'scope_notes': 'Synthetic scope only',
            'result_uom_id': self.kg.id, 'basis_uom_id': self.unit.id,
            'coefficient': '1.234567890123', 'product_id': self.product.id,
            'observed_from': '2026-01-01', 'observed_to': '2026-12-31', **kw,
        }

    def _file(self, user=None, **kw):
        return self.factors.with_user(user or self.editor).create(self._values(**kw))

    def test_exact_value_and_explicit_units(self):
        row = self._file(coefficient='123456789012.123456789012')
        self.assertEqual(row.coefficient, '123456789012.123456789012')
        self.assertEqual((row.result_uom_id, row.basis_uom_id), (self.kg, self.unit))
        for bad in ('NaN', 'Infinity', '-1', '0', '1e-13', '1000000000000', '1,2'):
            with self.assertRaises(ValidationError), self.env.cr.savepoint():
                self._file(edition='E2', coefficient=bad)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._file(edition='E2', basis_uom_id=False)
        with self.assertRaises(CheckViolation), self.env.cr.savepoint():
            self._file(edition='E2', observed_to='2025-01-01')

    def test_company_role_boundaries(self):
        row = self._file()
        for actor in (self.foreign, self.no_role, self.no_logistics):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.with_user(actor).read(['source_reference'])
        for actor in (self.no_role, self.no_logistics):
            for edition in ('E1', 'UNFILED'):
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    self._file(actor, edition=edition)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(company_id=self.other.id)
        self.assertEqual(self._file(self.foreign).company_id, self.other)
        self.assertFalse(self.factors.with_user(self.foreign).search([('id', '=', row.id)]))

    def test_separate_editions_and_no_direct_approval_or_deletion(self):
        row = self._file()
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._file(code=' demo-factor ')
        second = self._file(edition='E2', coefficient='2.000')
        self.assertEqual((row.coefficient, row.edition, second.coefficient), ('1.234567890123', 'E1', '2'))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(edition='E3', state='reviewed')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.factors.with_user(self.editor).with_context(default_state='reviewed').create(self._values(edition='E3'))
        for operation in (lambda: row.with_user(self.reviewer).write({'state': 'reviewed'}),
                          lambda: row.sudo().write({'coefficient': '2'}),
                          lambda: row.sudo().unlink(), lambda: row.sudo().copy()):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                operation()

    def test_source_review_independent_and_no_native_transaction(self):
        before = self.product.read(['write_date', 'uom_id'])
        snapshots = {name: self.env[name].search_count([]) for name in ('stock.move', 'account.move')
                     if name in self.env}
        row = self._file()
        for actor in (self.editor, self.filer, self.foreign):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.with_user(actor).action_record_source_review()
        self.assertTrue(row.with_user(self.reviewer).action_record_source_review())
        when = row.reviewed_at
        self.assertTrue(row.with_user(self.reviewer).action_record_source_review())
        self.assertEqual((row.state, row.reviewed_by_id, row.reviewed_at), ('reviewed', self.reviewer, when))
        self.assertEqual(self.product.read(['write_date', 'uom_id']), before)
        self.assertEqual({name: self.env[name].search_count([]) for name in snapshots}, snapshots)

    def test_arabic_warning_and_reference_only_document_handling(self):
        row = self._file()
        attachment = self.env['ir.attachment'].with_user(self.editor)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            attachment.with_context(default_res_model=row._name).create({'name': 'Synthetic file', 'res_id': row.id})
        staged = attachment.create({'name': 'Synthetic staging file'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            staged.write({'res_model': row._name, 'res_id': row.id})
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_marine_environment_factor'),
        ])._update_translations(filter_lang='ar_001')
        view = row.with_context(lang='ar_001').get_view(
            self.env.ref('mg_marine_environment_factor.factor_form').id, 'form')
        self.assertIn('لا تعتمد مراجعة المصدر عامل انبعاثات لأغراض التقارير', view['arch'])

    def test_bilingual_register_labels_separate_facts_from_review_status(self):
        row = self._file()
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_marine_environment_factor'),
        ])._update_translations(filter_lang='ar_001')
        for view_xmlid, view_type, source, translation in [('factor_list', 'list', 'Factor source review', 'مراجعة مصدر المعامل'), ('factor_form', 'form', 'Recorded source and observation period', 'المصدر الموثّق وفترة الرصد'), ('factor_form', 'form', 'Recorded coefficient and units', 'المعامل الموثّق ووحدات القياس'), ('factor_form', 'form', 'Source review record', 'سجل مراجعة المصدر')]:
            view = self.env.ref('mg_marine_environment_factor.' + view_xmlid)
            for lang, expected in (('en_US', source), ('ar_001', translation)):
                arch = row.with_user(self.editor).with_context(lang=lang).get_view(view.id, view_type)['arch']
                self.assertIn(expected, arch)
