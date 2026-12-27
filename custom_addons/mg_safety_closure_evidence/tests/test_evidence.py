from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestClosureEvidence(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        main = cls.env.company
        other = cls.env['res.company'].create({'name':'Synthetic evidence other company'})
        kind = cls.env['mg.vessel.type'].create({'name':'Synthetic evidence class'})
        vessel, other_vessel = cls.env['mg.vessel'].create([
            {'name':f'Synthetic {code}','code':code,'vessel_type_id':kind.id} for code in ('CL1','CL2')
        ])
        ue = cls.env(context=dict(cls.env.context, no_reset_password=True))
        investigator = 'mg_safety_investigation.group_investigator'
        planner = 'mg_safety_action_plan.group_action_planner'
        revision = 'mg_safety_due_revision.group_deadline_editor'
        reviewer = 'mg_safety_effectiveness.group_effectiveness_reviewer'

        def actor(name, groups, company=main, **extra):
            return new_test_user(ue, login='ev_'+name, company_id=company.id, company_ids=[Command.set(company.ids)],
                                 groups=','.join(['mg_logistics_core.group_logistics_user',*groups]), **extra)

        cls.owner = actor('owner',[investigator,planner,revision])
        cls.viewer = actor('full_view',[investigator,planner,reviewer])
        cls.investigator = actor('investigator',[investigator])
        cls.limited = actor('limited',[investigator,planner,reviewer,'mg_maritime_security.group_vessel_restricted'],
                            mg_allowed_vessel_ids=[Command.set(other_vessel.ids)])
        cls.other = actor('other',[investigator,planner,reviewer],other)
        cls.reporter = actor('reporter',['mg_marine_safety.group_safety_reporter'])
        recipient = actor('recipient',['mg_marine_safety.group_safety_reviewer'])
        verifier = actor('verify',['mg_safety_investigation.group_verifier'])
        today=fields.Date.today()
        cls.event, unrelated_event = cls.env['mg.marine.safety.event'].with_user(cls.reporter).create([
            {'vessel_id':v.id,'name':f'Synthetic {v.name}','event_kind':'near_miss',
             'occurred_at':fields.Datetime.now()-timedelta(days=2),'observation':'Synthetic notes.'}
            for v in (vessel,other_vessel)
        ])
        for event in cls.event | unrelated_event:
            event.with_user(recipient).action_acknowledge()
        cls.case, cls.unrelated_case = cls.env['mg.safety.investigation'].with_user(cls.owner).create([
            {'event_id':event.id,'name':f'Synthetic inquiry {event.id}','findings':'Synthetic facts.',
             'contributing_factors':'Synthetic factors.'} for event in (cls.event,unrelated_event)
        ])
        cls.original, cls.pending, cls.unrelated_plan = cls.env['mg.safety.action.plan'].with_user(cls.owner).create([
            {'name':name,'investigation_id':case.id,'plan_ref':ref,'responsibility':'Synthetic operations',
             'due_on':today-timedelta(days=1)}
            for name,case,ref in [('Synthetic linked action',cls.case,'E1'),('Synthetic open action',cls.case,'E2'),
                                  ('Synthetic unrelated action',cls.unrelated_case,'E3')]
        ])
        cls.current_due = today+timedelta(days=1)
        cls.env['mg.safety.due.revision'].with_user(cls.owner).create({
            'plan_id':cls.original.id,'new_due_on':cls.current_due,'reason':'Synthetic operational evidence.',
        })
        cls.native, cls.unverified = cls.env['mg.safety.corrective.action'].with_user(cls.owner).create([
            {'investigation_id':cls.case.id,'name':name,'implemented_at':fields.Datetime.now(),
             'evidence_ref':ref,'implementation':'Synthetic proof.'}
            for name,ref in [('Synthetic verified','EV-1'),('Synthetic not verified','EV-2')]
        ])
        cls.native.with_user(verifier).action_verify_implementation()
        cls.original.write({'implementation_id':cls.native.id})
        cls.first, cls.second = cls.env['mg.safety.effectiveness.review'].with_user(cls.viewer).create([
            {'action_id':cls.native.id,'observed_at':fields.Datetime.now(),'evidence_ref':ref,
             'outcome':kind,'observation':'Synthetic evidence.'}
            for ref,kind in [('OBS-1','ineffective'),('OBS-2','effective')]
        ])

    def test_exact_native_sources_current_due_and_no_write(self):
        old = [(r.id,r.write_date) for r in (self.event,self.case,self.original,self.pending,self.native)]
        projected = self.case.with_user(self.viewer)
        self.assertCountEqual(projected.closure_plan_ids.ids,[self.original.id,self.pending.id])
        self.assertEqual(self.original.effective_due_on,self.current_due)
        self.assertCountEqual(projected.closure_implementation_ids.ids,[self.native.id,self.unverified.id])
        self.assertCountEqual(projected.closure_review_ids.ids,[self.first.id,self.second.id])
        self.assertEqual(old,[(r.id,r.write_date) for r in (self.event,self.case,self.original,self.pending,self.native)])
        self.assertEqual(self.event.state,'acknowledged')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            projected.write({'closure_plan_ids':[Command.clear()]})

    def test_role_change_does_not_inherit_cached_projection(self):
        full = self.case.with_user(self.viewer)
        self.assertTrue(full.closure_plan_visible and full.closure_review_visible)
        self.assertTrue(full.closure_plan_ids and full.closure_review_ids)
        restricted = self.case.with_user(self.investigator)
        self.assertFalse(restricted.closure_plan_visible or restricted.closure_review_visible)
        for field in ('closure_plan_ids', 'closure_review_ids'):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                restricted.read([field])
        self.assertCountEqual(restricted.closure_implementation_ids.ids,[self.native.id,self.unverified.id])
        self.assertTrue(full.closure_plan_ids and full.closure_review_ids)

    def test_company_vessel_and_parent_scope(self):
        for actor in (self.other,self.limited,self.reporter):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self.case.with_user(actor).read(['closure_plan_ids','closure_review_ids'])
        permitted = self.unrelated_case.with_user(self.limited)
        self.assertEqual(permitted.closure_plan_ids.ids,self.unrelated_plan.ids)
        self.assertFalse(permitted.closure_implementation_ids or permitted.closure_review_ids)

    def test_review_heading_and_readonly_arabic_form(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name','=','mg_safety_closure_evidence')])._update_translations(filter_lang='ar_001')
        form = self.case.with_user(self.viewer).with_context(lang='ar_001').get_view(
            self.env.ref('mg_safety_investigation.investigation_form').id,'form')
        self.assertIn('لا تُجيز هذه الشاشة الإقفال',form['arch'])
        self.assertIn('closure_evidence',form['arch'])

    def test_bilingual_evidence_sections_distinguish_plan_execution_and_outcome(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', 'in', [
            'mg_safety_investigation', 'mg_safety_action_plan', 'mg_safety_effectiveness',
            'mg_safety_closure_evidence',
        ])])._update_translations(filter_lang='ar_001')
        investigator_form = self.env.ref('mg_safety_investigation.investigation_form').id
        action_form = self.env.ref('mg_safety_investigation.corrective_action_form').id
        plan_form = self.env.ref('mg_safety_action_plan.plan_form').id
        review_form = self.env.ref('mg_safety_effectiveness.review_form').id
        phrases = {
            'ar_001': ('خطط الإجراءات والمواعيد السارية', 'تواريخ التنفيذ والتحقق', 'نتائج الفعالية المرصودة',
                       'التحقق المستقل من التنفيذ', 'ربط التنفيذ المتحقق منه استقلاليًا', 'الفعالية المرصودة بعد التنفيذ'),
            'en_US': ('Action plans and current deadlines', 'Implementation and verification dates',
                      'Observed effectiveness outcomes', 'Independent verification of implementation',
                      'Link independently verified implementation', 'Observed effectiveness after implementation'),
        }
        for lang, expected in phrases.items():
            case = self.case.with_user(self.viewer).with_context(lang=lang)
            arch = case.get_view(investigator_form, 'form')['arch']
            for text in expected[:3]:
                self.assertIn(text, arch)
            for row, form, text in zip((self.native, self.original, self.first),
                                       (action_form, plan_form, review_form), expected[3:]):
                self.assertIn(text, row.with_user(self.viewer).with_context(lang=lang).get_view(form, 'form')['arch'])
        self.assertFalse(self.unverified.verified_at)
        self.assertEqual(self.first.outcome, 'ineffective')
        self.assertEqual(self.second.outcome, 'effective')
        self.assertFalse(self.case.with_user(self.investigator).closure_review_visible)
