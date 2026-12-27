from psycopg2.errors import UniqueViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestMarineComplianceDrafts(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        main = cls.env.company
        cls.foreign = cls.env['res.company'].create({'name':'Synthetic foreign compliance company'})
        kind, foreign_kind = cls.env['mg.vessel.type'].create([
            {'name':'Synthetic class','company_id':c.id} for c in (main,cls.foreign)
        ])
        cls.ship, cls.hidden, cls.foreign_ship = cls.env['mg.vessel'].create([
            {'name':'Synthetic vessel '+code,'code':code,'company_id':c.id,'vessel_type_id':k.id}
            for code,c,k in (('CM1',main,kind),('CM2',main,kind),('CM3',cls.foreign,foreign_kind))
        ])
        user_env = cls.env(context=dict(cls.env.context,no_reset_password=True))
        drafter='mg_marine_compliance_register.group_drafter'
        reviewer='mg_marine_compliance_register.group_reviewer'
        logistics='mg_logistics_core.group_logistics_user'

        def actor(name, groups, company=main, **extra):
            return new_test_user(user_env,login='cd_'+name,company_id=company.id,
                                 company_ids=[Command.set(company.ids)],groups=','.join(groups),**extra)

        cls.editor=actor('editor',[logistics,reviewer])
        cls.reviewer=actor('reviewer',[logistics,reviewer])
        cls.outside=actor('outside',[logistics,reviewer],cls.foreign)
        cls.limited=actor('restricted',[logistics,reviewer,'mg_maritime_security.group_vessel_restricted'],
                          mg_allowed_vessel_ids=[Command.set(cls.hidden.ids)])
        cls.no_role=actor('no_role',[logistics])
        cls.no_logistics=actor('no_logistics',[drafter])
        cls.references=cls.env['mg.marine.compliance.reference']
        cls.proposals=cls.env['mg.marine.compliance.proposal']
        cls.reference=cls.references.with_user(cls.editor).create({
            'name':'Synthetic reference','code':'SYN-REF','edition':'Synthetic E1',
            'source_reference':'Synthetic indexed citation','scope_notes':'Provisional notes only.',
        })

    def _file(self, actor=None, **kw):
        return self.proposals.with_user(actor or self.editor).create({
            'reference_id':self.reference.id,'vessel_id':self.ship.id,'proposal_ref':'P-01',
            'tentative':'possible','rationale':'Synthetic draft reasoning.',**kw,
        })

    def test_internal_review_independent_and_no_operational_mutation(self):
        before = self.ship.read(['operational_state','write_date'])
        row=self._file()
        self.assertEqual(row.state,'draft')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.action_record_internal_review()
        self.assertTrue(row.with_user(self.reviewer).action_record_internal_review())
        when=row.reviewed_at
        self.assertTrue(row.with_user(self.reviewer).action_record_internal_review())
        self.assertEqual((row.state,row.reviewed_by_id,row.reviewed_at),('reviewed',self.reviewer,when))
        self.assertEqual(self.ship.read(['operational_state','write_date']),before)

    def test_multi_company_and_vessel_isolation(self):
        real=self._file()
        hidden=self._file(vessel_id=self.hidden.id,proposal_ref='P-02')
        self.assertEqual(hidden.with_user(self.limited).tentative,'possible')
        for user in (self.outside,self.limited,self.no_logistics):
            self.assertFalse(self.proposals.with_user(user).search([('id','=',real.id)]))
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                real.with_user(user).read(['rationale'])
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._file(user)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.reference.with_user(self.outside).read(['scope_notes'])
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(vessel_id=self.foreign_ship.id)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(self.no_role)

    def test_deduplication_draft_fields_and_frozen_editions(self):
        row=self._file()
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._file(proposal_ref=' P-01 ')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(proposal_ref='P-02',state='reviewed')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.with_user(self.reviewer).write({'reviewed_by_id':self.reviewer.id})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.reference.sudo().write({'edition':'Changed'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.sudo().unlink()
        next_ref=self.references.with_user(self.editor).create({
            'name':'Synthetic reference revision','code':'SYN-REF','edition':'Synthetic E2',
            'source_reference':'Synthetic separate citation','scope_notes':'Provisional revision.',
        })
        other=self._file(reference_id=next_ref.id)
        self.assertNotEqual(row.reference_id,other.reference_id)
        self.assertEqual(self.reference.edition,'Synthetic E1')

    def test_arabic_non_binding_warning_and_private_attachments(self):
        row=self._file()
        for source in (self.reference,row):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self.env['ir.attachment'].with_user(self.editor).with_context(default_res_model=source._name).create({
                    'name':'Synthetic file','res_id':source.id,
                })
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name','=','mg_marine_compliance_register')])._update_translations(filter_lang='ar_001')
        view=row.with_context(lang='ar_001').get_view(self.env.ref('mg_marine_compliance_register.proposal_form').id,'form')
        self.assertIn('لا تحدد المراجعة الداخلية الانطباق القانوني',view['arch'])

    def test_bilingual_register_labels_separate_facts_from_review_status(self):
        row = self._file()
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_marine_compliance_register'),
        ])._update_translations(filter_lang='ar_001')
        for view_xmlid, view_type, source, translation in [('proposal_form', 'form', 'Draft applicability assessment', 'تقييم الانطباق الأولي'), ('proposal_form', 'form', 'Internal review record', 'سجل المراجعة الداخلية'), ('proposal_list', 'list', 'Internal review status', 'حالة المراجعة الداخلية')]:
            view = self.env.ref('mg_marine_compliance_register.' + view_xmlid)
            for lang, expected in (('en_US', source), ('ar_001', translation)):
                arch = row.with_user(self.editor).with_context(lang=lang).get_view(view.id, view_type)['arch']
                self.assertIn(expected, arch)
