from datetime import datetime, timedelta

from psycopg2.errors import ExclusionViolation

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestCrewWorkRest(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.model = cls.env['mg.crew.work.rest']
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Synthetic foreign work-rest company'})
        cls.employee, cls.second = cls.env['hr.employee'].create([
            {'name': name, 'company_id': cls.company.id}
            for name in ('Synthetic crew interval subject', 'Synthetic second subject')
        ])
        cls.foreign = cls.env['hr.employee'].create({'name': 'Synthetic foreign subject', 'company_id': cls.other.id})
        env = cls.env['res.users'].with_context(no_reset_password=True).env

        def actor(login, groups, company=cls.company):
            return new_test_user(env, login=login, groups=groups, company_id=company.id,
                                 company_ids=[Command.set(company.ids)])

        cls.registrar = actor('wr_registrar', 'hr.group_hr_user,mg_crew_work_rest.group_work_rest_registrar')
        cls.supervisor = actor('wr_super', 'hr.group_hr_user,mg_crew_work_rest.group_work_rest_supervisor')
        cls.hr_only = actor('wr_hr_only', 'hr.group_hr_manager')
        cls.without_hr = actor('wr_no_hr', 'mg_crew_work_rest.group_work_rest_supervisor')
        cls.foreign_clerk = actor('wr_foreign', 'hr.group_hr_user,mg_crew_work_rest.group_work_rest_supervisor', cls.other)
        cls.restricted = actor('wr_restricted', 'hr.group_hr_user,mg_crew_work_rest.group_work_rest_supervisor,'
                               'mg_logistics_core.group_logistics_manager,mg_maritime_security.group_vessel_restricted')
        cls.start = datetime(2026, 5, 5, 22, 30)
        cls.finish = cls.start + timedelta(hours=4, minutes=30)

    def _as(self, rows, actor):
        return rows.with_user(actor).with_context(allowed_company_ids=actor.company_ids.ids)

    def _record(self, **overrides):
        return self._as(self.model, self.registrar).create(dict({
            'employee_id': self.employee.id, 'company_id': self.company.id, 'kind': 'work',
            'start_at': self.start, 'end_at': self.finish,
        }, **overrides))

    def test_midnight_adjacent_and_gaps_are_not_inferred(self):
        assignment_count = self.env['mg.vessel.crew.assignment'].search_count([])
        first = self._record()
        second = self._record(kind='rest', start_at=self.finish, end_at=self.finish + timedelta(hours=3))
        third = self._record(start_at=self.finish + timedelta(hours=5), end_at=self.finish + timedelta(hours=6))
        self.assertEqual([first.duration_hours, second.duration_hours, third.duration_hours], [4.5, 3.0, 1.0])
        self.assertEqual(self.model.search_count([('employee_id', '=', self.employee.id)]), 3)
        self.assertEqual(self.env['mg.vessel.crew.assignment'].search_count([]), assignment_count)

    def test_overlap_and_duplicate_rejected_without_rejecting_another_employee(self):
        first = self._record()
        for overrides in ({}, {'kind': 'rest', 'start_at': self.finish - timedelta(minutes=1),
                                'end_at': self.finish + timedelta(minutes=1)}):
            with self.assertRaises(ExclusionViolation), self.env.cr.savepoint():
                self._record(**overrides)
        different = self._record(employee_id=self.second.id, kind='rest')
        self.assertEqual(different.duration_hours, first.duration_hours)

    def test_invalid_dates_and_controlled_fields(self):
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._record(end_at=self.start)
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._record(end_at=self.start - timedelta(seconds=1))
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._record(state='void')
        work = self._record()
        actor = self._as(work, self.supervisor)
        for values in ({'state': 'void'}, {'duration_hours': 0},
                       {'employee_id': self.second.id}, {'end_at': self.start}):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                actor.write(values)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            work.sudo().unlink()

    def test_void_and_replace_preserves_original_and_audits(self):
        work = self._record()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            work.action_void_for_correction()
        review = self._as(work, self.supervisor)
        review.action_void_for_correction()
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            review.action_void_for_correction()
        repl = self._record(kind='rest')
        self.assertEqual(work.state, 'void')
        self.assertEqual((work.voided_by_id, work.end_at, repl.state), (self.supervisor, self.finish, 'recorded'))
        self.assertTrue(work.voided_at)
        events = self.env['mg.audit.event'].search([('res_model', '=', work._name), ('res_id', '=', work.id)])
        self.assertCountEqual(events.mapped('event'), ['crew_work_rest_recorded', 'crew_work_rest_voided'])
        self.assertFalse(any(events.mapped('detail')))

    def test_company_roles_and_transferred_worker_privacy(self):
        work = self._record()
        for actor in (self.hr_only, self.without_hr, self.foreign_clerk, self.restricted):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                self._as(work, actor).read(['start_at'])
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._record(employee_id=self.foreign.id)
        self.assertEqual(work.start_at, self.start)
        self.employee.company_id = self.other
        self.assertFalse(self._as(self.model, self.registrar).search([('id', '=', work.id)]))
        self.assertFalse(self._as(self.model, self.foreign_clerk).search([('id', '=', work.id)]))

    def test_attachment_protection_and_arabic_form(self):
        work = self._record()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.env['ir.attachment'].with_user(self.registrar).with_context(
                default_res_model=work._name, default_res_id=work.id).create({'name': 'synthetic fixture'})
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_crew_work_rest')])._update_translations(filter_lang='ar_001')
        ar = self._as(work, self.supervisor).with_context(lang='ar_001')
        self.assertEqual(ar.fields_get(['duration_hours'])['duration_hours']['string'], 'الساعات المسجلة')
        arch = ar.get_view(self.env.ref('mg_crew_work_rest.work_rest_form').id, 'form')['arch']
        self.assertIn('إبطال للتصحيح', arch)

        for lang, interval, retained in (
            ('ar_001', 'الفترة الفعلية المسجّلة', 'تبقى الفترة المُبطلة في السجل'),
            ('en_US', 'Actual recorded interval', 'The voided interval remains in the log'),
        ):
            form_id = self.env.ref('mg_crew_work_rest.work_rest_form').id
            view = self._as(work, self.registrar).with_context(lang=lang).get_view(form_id, 'form')['arch']
            self.assertIn(interval, view)
            self.assertIn(retained, view)
            self.assertNotIn('name="action_void_for_correction"', view)
