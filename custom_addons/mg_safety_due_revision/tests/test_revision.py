from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSafetyDueRevision(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.model = cls.env['mg.safety.due.revision']
        company = cls.env.company
        foreign = cls.env['res.company'].create({'name': 'Synthetic foreign deadline company'})
        kind = cls.env['mg.vessel.type'].create({'name': 'Synthetic deadline class'})
        vessel, other_vessel = cls.env['mg.vessel'].create([
            {'name': f'Synthetic {code}', 'code': code, 'vessel_type_id': kind.id}
            for code in ('DL1','DL2')
        ])
        ue = cls.env(context=dict(cls.env.context, no_reset_password=True))
        investigator = 'mg_safety_investigation.group_investigator'
        planner = 'mg_safety_action_plan.group_action_planner'
        editor = 'mg_safety_due_revision.group_deadline_editor'

        def actor(name, groups, c=company, **kw):
            return new_test_user(ue, login=name, company_id=c.id, company_ids=[Command.set(c.ids)],
                                 groups=','.join(['mg_logistics_core.group_logistics_user', *groups]), **kw)

        investigator_actor = actor('due_inv', [investigator])
        recipient = actor('due_ack', ['mg_marine_safety.group_safety_reviewer'])
        cls.verifier = actor('due_verify', ['mg_safety_investigation.group_verifier'])
        cls.planner = actor('due_plan', [investigator, planner])
        cls.editor = actor('due_editor', [investigator, planner, editor])
        cls.other = actor('due_other', [investigator, planner, editor], foreign)
        cls.limited = actor('due_restrict', [investigator, planner, editor, 'mg_maritime_security.group_vessel_restricted'],
                            mg_allowed_vessel_ids=[Command.set(other_vessel.ids)])
        cls.editor_only = actor('due_editor_only', [editor])
        cls.event = cls.env['mg.marine.safety.event'].with_user(investigator_actor).create({
            'name':'Synthetic deadline report','vessel_id':vessel.id,'event_kind':'incident',
            'occurred_at':fields.Datetime.now()-timedelta(days=2),'observation':'Synthetic facts.',
        })
        cls.event.with_user(recipient).action_acknowledge()
        cls.case = cls.env['mg.safety.investigation'].with_user(investigator_actor).create({
            'name':'Synthetic deadline case','event_id':cls.event.id,'findings':'Synthetic facts.',
            'contributing_factors':'Synthetic factors.',
        })
        cls.today = fields.Date.context_today(cls.model.with_user(cls.editor))
        cls.plan = cls.env['mg.safety.action.plan'].with_user(cls.planner).create({
            'investigation_id':cls.case.id,'name':'Synthetic planned action','plan_ref':'DDL01',
            'responsibility':'Synthetic function','due_on':cls.today-timedelta(days=1),
        })
        cls.implementation = cls.env['mg.safety.corrective.action'].with_user(investigator_actor).create({
            'investigation_id':cls.case.id,'name':'Synthetic implementation','implemented_at':fields.Datetime.now(),
            'evidence_ref':'DDLIMP','implementation':'Synthetic proof.',
        })

    def _revise(self, actor=None, **kw):
        return self.model.with_user(actor or self.editor).create({
            'plan_id':self.plan.id,'new_due_on':self.today+timedelta(days=1),
            'reason':'Synthetic operating constraint.', **kw,
        })

    def test_revision_history_and_effective_tracking(self):
        original = self.plan.due_on
        before = (self.event.write_date,self.case.write_date,self.event.state)
        self.assertEqual(self.plan.status,'overdue')
        first = self._revise()
        self.assertEqual((self.plan.due_on,self.plan.effective_due_on,self.plan.status),
                         (original,first.new_due_on,'open'))
        second = self._revise(new_due_on=self.today-timedelta(days=3))
        self.assertEqual((first.revision_no,first.previous_due_on),(1,original))
        self.assertEqual((second.revision_no,second.previous_due_on),(2,first.new_due_on))
        self.assertEqual(second.create_uid,self.editor)
        self.assertEqual(second.reason,'Synthetic operating constraint.')
        self.assertEqual((self.plan.due_on,self.plan.effective_due_on,self.plan.status),
                         (original,second.new_due_on,'overdue'))
        self.assertEqual(before,(self.event.write_date,self.case.write_date,self.event.state))

    def test_roles_company_vessel_and_forgery(self):
        row = self._revise()
        for actor in (self.other,self.limited,self.editor_only):
            self.assertFalse(self.model.with_user(actor).search([('id','=',row.id)]))
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._revise(actor)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._revise(self.planner)
        for kwargs in ({'revision_no':2},{'previous_due_on':self.today},{'create_uid':self.planner.id}):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._revise(**kwargs)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.plan.with_user(self.editor).write({'current_deadline_revision_id':False})

    def test_reject_same_date_missing_reason_and_immutable_history(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._revise(new_due_on=self.plan.due_on)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._revise(reason=' ')
        row = self._revise()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.sudo().write({'reason':'Different facts'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.sudo().unlink()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._revise(new_due_on=row.new_due_on)
        self.implementation.with_user(self.verifier).action_verify_implementation()
        self.plan.write({'implementation_id':self.implementation.id})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._revise(new_due_on=self.today+timedelta(days=2))

    def test_arabic_filters_and_no_attachments(self):
        row = self._revise()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.env['ir.attachment'].with_user(self.editor).with_context(default_res_model=row._name).create({
                'name':'Synthetic file','res_id':row.id,
            })
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name','=','mg_safety_due_revision')])._update_translations(filter_lang='ar_001')
        a = row.with_context(lang='ar_001').get_view(self.env.ref('mg_safety_due_revision.due_revision_form').id,'form')
        self.assertIn('لا يغيّر تعديل الموعد',a['arch'])
        search = self.plan.get_view(self.env.ref('mg_safety_action_plan.plan_search').id,'search')
        self.assertIn('effective_due_on',search['arch'])
