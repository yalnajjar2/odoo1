from datetime import timedelta

from psycopg2.errors import UniqueViolation

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestSafetyActionPlan(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.model = cls.env['mg.safety.action.plan']
        company = cls.env.company
        foreign = cls.env['res.company'].create({'name': 'Synthetic foreign planning company'})
        kind = cls.env['mg.vessel.type'].create({'name': 'Synthetic planning class'})
        ship, other_ship = cls.env['mg.vessel'].create([
            {'name': 'Synthetic ' + code, 'code': code, 'vessel_type_id': kind.id}
            for code in ('PLAN1', 'PLAN2')
        ])
        user_env = cls.env(context=dict(cls.env.context, no_reset_password=True))
        investigator = 'mg_safety_investigation.group_investigator'
        planner = 'mg_safety_action_plan.group_action_planner'

        def actor(login, groups, c=company, **kwargs):
            return new_test_user(user_env, login=login, company_id=c.id, company_ids=[Command.set(c.ids)],
                                 groups=','.join(['mg_logistics_core.group_logistics_user', *groups]), **kwargs)

        cls.investigator = actor('sap_inv', [investigator])
        cls.verifier = actor('sap_verify', ['mg_safety_investigation.group_verifier'])
        cls.planner = actor('sap_planner', [investigator, planner])
        cls.outside = actor('sap_outside', [investigator, planner], foreign)
        cls.limited = actor('sap_limited', [investigator, planner, 'mg_maritime_security.group_vessel_restricted'],
                            mg_allowed_vessel_ids=[Command.set(other_ship.ids)])
        cls.planner_only = actor('sap_no_inv', [planner])
        Event = cls.env['mg.marine.safety.event'].with_user(cls.investigator)
        cls.event, other_event = Event.create([
            {'vessel_id': ship.id, 'name': 'Synthetic ' + name, 'event_kind': 'incident',
             'occurred_at': fields.Datetime.now() - timedelta(hours=1), 'observation': 'Synthetic facts.'}
            for name in ('planning report', 'unrelated report')
        ])
        recipient = actor('sap_receive', ['mg_marine_safety.group_safety_reviewer'])
        for ev in (cls.event, other_event):
            ev.with_user(recipient).action_acknowledge()
        Case = cls.env['mg.safety.investigation'].with_user(cls.investigator)
        cls.case, other_case = Case.create([
            {'event_id': ev.id, 'name': 'Synthetic case', 'findings': 'Synthetic facts.',
             'contributing_factors': 'Synthetic cause.'}
            for ev in (cls.event, other_event)
        ])
        Act = cls.env['mg.safety.corrective.action'].with_user(cls.investigator)
        cls.implementation, cls.extra_implementation, cls.unrelated = Act.create([
            {'investigation_id': case.id, 'name': 'Synthetic implementation',
             'implemented_at': fields.Datetime.now(), 'evidence_ref': ref, 'implementation': 'Synthetic proof.'}
            for case, ref in ((cls.case, 'PLAN-I1'), (cls.case, 'PLAN-I2'), (other_case, 'PLAN-E1'))
        ])

    def _plan(self, actor=None, **vals):
        return self.model.with_user(actor or self.planner).create({
            'investigation_id': self.case.id, 'name': 'Synthetic operational due action',
            'responsibility': 'Synthetic technical team', 'due_on': fields.Date.today(),
            'plan_ref': 'PLAN-01', **vals,
        })

    def test_due_date_status_and_verified_link_preserve_source(self):
        today = fields.Date.context_today(self.model.with_user(self.planner))
        row = self._plan(due_on=today - timedelta(days=1))
        current = self._plan(due_on=today, plan_ref='PLAN-02')
        self.assertEqual((row.status, current.status), ('overdue', 'open'))
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            row.write({'implementation_id': self.implementation.id})
        self.implementation.with_user(self.verifier).action_verify_implementation()
        original = [(x.id, x.write_date) for x in (self.event, self.case, self.implementation)]
        self.assertTrue(row.write({'implementation_id': self.implementation.id}))
        self.assertEqual((row.status, row.linked_by_id), ('linked', self.planner))
        stamp = row.linked_at
        self.assertTrue(row.write({'implementation_id': self.implementation.id}))
        self.assertEqual(stamp, row.linked_at)
        self.assertEqual(original, [(x.id, x.write_date) for x in (self.event, self.case, self.implementation)])
        self.assertEqual(self.event.state, 'acknowledged')

    def test_unique_link_scope_and_immutable_plan_terms(self):
        row = self._plan()
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._plan(plan_ref=' PLAN-01 ')
        second = self._plan(plan_ref='PLAN-02')
        for action in (self.implementation, self.extra_implementation, self.unrelated):
            action.with_user(self.verifier).action_verify_implementation()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            row.write({'implementation_id': self.unrelated.id})
        row.write({'implementation_id': self.implementation.id})
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            second.write({'implementation_id': self.implementation.id})
        for vals in ({'implementation_id': False}, {'implementation_id': self.extra_implementation.id},
                     {'linked_by_id': self.verifier.id}, {'due_on': fields.Date.today()}):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.write(vals)

    def test_acl_company_vessel_and_source_binding(self):
        row = self._plan()
        for actor in (self.limited, self.outside, self.planner_only):
            self.assertFalse(self.model.with_user(actor).search([('id', '=', row.id)]))
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.with_user(actor).read(['name'])
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.with_user(actor).write({'implementation_id': self.implementation.id})
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._plan(actor)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._plan(self.investigator)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._plan(implementation_id=self.implementation.id)

    def test_arabic_search_and_no_attachments(self):
        row = self._plan()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.env['ir.attachment'].with_user(self.planner).with_context(default_res_model=row._name).create({
                'name': 'Synthetic proof', 'res_id': row.id,
            })
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.sudo().unlink()
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name','=','mg_safety_action_plan')])._update_translations(filter_lang='ar_001')
        arch = row.with_context(lang='ar_001').get_view(self.env.ref('mg_safety_action_plan.plan_search').id, 'search')['arch']
        self.assertIn('بانتظار دليل التنفيذ', arch)
