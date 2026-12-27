from uuid import uuid4

from psycopg2.errors import UniqueViolation
from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestEnvironmentalMeasurementPlan(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        cls.foreign = cls.env['res.company'].create({'name': 'Synthetic external planning company'})
        kind, other_kind = cls.env['mg.vessel.type'].create([
            {'name': 'Synthetic plan vessel class', 'company_id': c.id} for c in (company, cls.foreign)
        ])
        cls.ship, cls.hidden, cls.external = cls.env['mg.vessel'].create([
            {'name': 'Synthetic ' + code, 'code': code, 'company_id': c.id, 'vessel_type_id': k.id}
            for code, c, k in (('ENV1', company, kind), ('ENV2', company, kind), ('ENV3', cls.foreign, other_kind))
        ])
        uom = cls.env.ref('uom.product_uom_kgm')
        product = cls.env['product.product'].create({'name': 'Synthetic observation fuel', 'uom_id': uom.id})
        cls.tanks = cls.env['mg.bunker.tank'].create([
            {'name': 'Synthetic tank', 'code': 'SYN-T', 'vessel_id': v.id, 'product_id': product.id,
             'capacity': 100, 'uom_id': uom.id, 'specification_reference': 'Synthetic source'}
            for v in (cls.ship, cls.hidden, cls.external)
        ])
        cls.readings = cls.env['mg.bunker.reading'].with_context(
            allowed_company_ids=[company.id, cls.foreign.id],
        ).create([
            {'tank_id': t.id, 'client_reference': str(uuid4()), 'observed_at': fields.Datetime.now(), 'quantity': 20}
            for t in cls.tanks
        ])
        env = cls.env(context=dict(cls.env.context, no_reset_password=True))
        logistics = 'mg_logistics_core.group_logistics_user'
        filer = 'mg_marine_environment_factor.group_filer'

        def actor(name, groups, c=company, **kw):
            return new_test_user(env, login='environment_plan_' + name, company_id=c.id,
                                 company_ids=[Command.set(c.ids)], groups=','.join(groups), **kw)

        cls.editor = actor('editor', [logistics, filer])
        cls.outside = actor('outside', [logistics, filer], cls.foreign)
        cls.limited = actor('limited', [logistics, filer, 'mg_maritime_security.group_vessel_restricted'],
                            mg_allowed_vessel_ids=[Command.set(cls.hidden.ids)])
        cls.no_logistics = actor('no_logistics', [filer])
        cls.plans = cls.env['mg.marine.environment.plan']
        cls.links = cls.env['mg.marine.environment.observation.link']

    def _plan(self, user=None, **kw):
        return self.plans.with_user(user or self.editor).create({
            'vessel_id': self.ship.id, 'code': 'OBS-PLAN', 'planned_on': '2026-12-24',
            'purpose': 'Synthetic tank observation only', **kw,
        })

    def _link(self, plan, reading=None, user=None):
        return self.links.with_user(user or self.editor).create({
            'plan_id': plan.id, 'reading_id': (reading or self.readings[0]).id,
        })

    def test_planning_before_evidence_and_native_observation_unchanged(self):
        plan = self._plan()
        self.assertFalse(plan.observation_ids)
        selected = self.readings[0]
        before = selected.read(['quantity', 'uom_id', 'write_date'])
        self.assertEqual(plan.action_link_observation()['context']['default_plan_id'], plan.id)
        link = self._link(plan)
        self.assertEqual(link.action_open_observation()['res_id'], selected.id)
        self.assertEqual(plan.observation_ids, link)
        self.assertEqual(selected.read(['quantity', 'uom_id', 'write_date']), before)
        self.assertNotIn('quantity', self.links._fields)
        self.assertEqual(self.env['mg.bunker.reading'].search_count([('id', 'in', self.readings.ids)]), len(self.readings))

    def test_company_vessel_and_filing_roles(self):
        plan = self._plan()
        link = self._link(plan)
        for actor in (self.outside, self.limited, self.no_logistics):
            for record in (plan, link):
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    record.with_user(actor).read()
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._link(plan, user=actor)
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                link.with_user(actor).action_open_observation()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._link(plan, reading=self.readings[1])
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._link(plan, reading=self.readings[2])
        allowed = self._plan(user=self.limited, vessel_id=self.hidden.id)
        self.assertEqual(self._link(allowed, self.readings[1], self.limited).vessel_id, self.hidden)

    def test_retained_links_reject_duplicate_and_direct_mutations(self):
        plan = self._plan()
        link = self._link(plan)
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._link(plan)
            self.env.flush_all()
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            self._plan(code=' obs-plan ')
            self.env.flush_all()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            plan.sudo().write({'code': 'changed'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            link.sudo().unlink()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.plans.with_user(self.editor).with_context(default_observation_ids=[]).create({
                'vessel_id': self.ship.id, 'code': 'NEW', 'planned_on': '2026-12-24', 'purpose': 'Synthetic',
            })
        correction = self.env['mg.bunker.reading'].create({
            'tank_id': self.tanks[0].id, 'client_reference': str(uuid4()), 'observed_at': fields.Datetime.now(),
            'quantity': 19, 'correction_of_id': self.readings[0].id, 'correction_reason': 'Synthetic correction',
        })
        other_link = self._link(plan, correction)
        self.assertNotEqual(link, other_link)
        self.assertEqual(link.reading_id, self.readings[0])

    def test_arabic_balance_warning_and_no_attachment(self):
        plan = self._plan()
        link = self._link(plan)
        for ref in (plan, link):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self.env['ir.attachment'].with_user(self.editor).with_context(default_res_model=ref._name).create({
                    'name': 'Synthetic attachment', 'res_id': ref.id,
                })
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_marine_environment_plan'),
        ])._update_translations(filter_lang='ar_001')
        result = plan.with_context(lang='ar_001').get_view(
            self.env.ref('mg_marine_environment_plan.plan_form').id, 'form')
        self.assertIn('قراءة الخزان تسجّل رصيدًا مقاسًا، ولا تثبت استهلاك الوقود', result['arch'])

    def test_bilingual_plan_and_reference_architecture(self):
        plan = self._plan()
        link = self._link(plan)
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_marine_environment_plan'),
        ])._update_translations(filter_lang='ar_001')
        for record, xmlid, en_terms, ar_terms in (
            (plan, 'plan_form',
             ('Planning details', 'Reference linked on', 'calculation of emissions'),
             ('بيانات التخطيط', 'تاريخ ووقت ربط المرجع', 'احتساب الانبعاثات')),
            (link, 'observation_link_form',
             ('Original reading reference', 'The source reading is not modified.'),
             ('مرجع القراءة الأصلية', 'تبقى القراءة الأصلية دون تعديل.')),
        ):
            view_id = self.env.ref('mg_marine_environment_plan.' + xmlid).id
            for lang, terms in (('en_US', en_terms), ('ar_001', ar_terms)):
                arch = record.with_user(self.editor).with_context(lang=lang).get_view(view_id, 'form')['arch']
                for term in terms:
                    self.assertIn(term, arch)
