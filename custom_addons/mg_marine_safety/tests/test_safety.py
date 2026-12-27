from datetime import timedelta

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged
from odoo.tools.safe_eval import safe_eval


@tagged('post_install', '-at_install')
class TestSafetyRegister(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.model = cls.env['mg.marine.safety.event']
        cls.company = cls.env.company
        cls.other = cls.env['res.company'].create({'name': 'Synthetic other safety company'})
        local_type, foreign_type = cls.env['mg.vessel.type'].create([
            {'name': 'Synthetic safety type', 'company_id': company.id}
            for company in (cls.company, cls.other)
        ])
        cls.vessel, cls.hidden, cls.foreign_vessel = cls.env['mg.vessel'].create([
            {'name': 'Synthetic safety ' + code, 'code': code, 'company_id': company.id,
             'vessel_type_id': (local_type if company == cls.company else foreign_type).id}
            for code, company in [('SYN1', cls.company), ('SYN2', cls.company), ('SYN3', cls.other)]
        ])
        logistics = 'mg_logistics_core.group_logistics_user'
        reporter = 'mg_marine_safety.group_safety_reporter'
        reviewer = 'mg_marine_safety.group_safety_reviewer'

        def actor(login, groups, company=cls.company, **kwargs):
            return new_test_user(cls.env(context=dict(cls.env.context, no_reset_password=True)), login=login, groups=groups, company_id=company.id,
                                 company_ids=[Command.set(company.ids)], **kwargs)

        cls.reporter = actor('safety_reporter', f'{logistics},{reporter}')
        cls.reviewer = actor('safety_reviewer', f'{logistics},{reviewer}')
        cls.logistics_only = actor('safety_logistics_only', logistics)
        cls.safety_only = actor('safety_without_native_access', reviewer)
        cls.outside = actor('safety_outside', f'{logistics},{reviewer}', cls.other)
        cls.restricted = actor('safety_restricted', f'{reviewer},mg_logistics_core.group_logistics_manager,'
                               'mg_maritime_security.group_vessel_restricted',
                               mg_allowed_vessel_ids=[Command.set(cls.vessel.ids)])

    def _file(self, actor=None, **kwargs):
        return self.model.with_user(actor or self.reporter).create({
            'name': 'Synthetic near miss', 'company_id': self.company.id, 'vessel_id': self.vessel.id,
            'occurred_at': fields.Datetime.now() - timedelta(minutes=10), 'event_kind': 'near_miss',
            'observation': 'Synthetic operational facts only', **kwargs,
        })

    def test_independent_acknowledgement_repeat_and_audit(self):
        row = self._file(self.reviewer)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.action_acknowledge()
        row = self._file()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.action_acknowledge()
        self.assertTrue(row.with_user(self.reviewer).action_acknowledge())
        self.assertTrue(row.with_user(self.reviewer).action_acknowledge())
        self.assertFalse(self.env['mg.audit.event'].with_user(self.restricted).search([
            ('res_model', '=', row._name), ('res_id', '=', row.id)]))
        self.assertEqual(row.state, 'acknowledged')
        self.assertEqual(row.acknowledged_by_id, self.reviewer)
        self.assertTrue(row.acknowledged_at)
        audit = self.env['mg.audit.event'].search([('res_model', '=', row._name), ('res_id', '=', row.id)])
        self.assertCountEqual(audit.mapped('event'), [
            'marine_safety_event_reported', 'marine_safety_event_acknowledged'])
        self.assertFalse(any(audit.mapped('detail')))

    def test_scope_on_create_search_read_and_action(self):
        row = self._file()
        hidden = self._file(vessel_id=self.hidden.id)
        self.assertEqual(row.with_user(self.restricted).state, 'reported')
        for actor, target in [(self.outside, row), (self.restricted, hidden),
                              (self.logistics_only, row), (self.safety_only, row)]:
            if actor == self.logistics_only:
                with self.assertRaises(AccessError), self.env.cr.savepoint():
                    self.model.with_user(actor).search([('id', '=', target.id)])
            else:
                self.assertFalse(self.model.with_user(actor).search([('id', '=', target.id)]))
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                target.with_user(actor).read(['observation'])
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                target.with_user(actor).action_acknowledge()
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(self.restricted, vessel_id=self.hidden.id)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(vessel_id=self.foreign_vessel.id)

    def test_controls_and_immutable_facts(self):
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self._file(self.reviewer, state='acknowledged')
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            self.model.with_user(self.reviewer).with_context(default_create_uid=self.reporter.id).create({})
        with self.assertRaises(ValidationError), self.env.cr.savepoint():
            self._file(occurred_at=fields.Datetime.now() + timedelta(hours=1))
        row = self._file()
        for vals in ({'state': 'acknowledged'}, {'vessel_id': self.hidden.id}, {'observation': 'new facts'}):
            with self.assertRaises(AccessError), self.env.cr.savepoint():
                row.with_user(self.reviewer).write(vals)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            row.sudo().unlink()

    def test_attachment_block_and_arabic_view(self):
        row = self._file()
        attachments = self.env['ir.attachment'].with_user(self.reporter)
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            attachments.with_context(default_res_model=row._name).create({'name': 'Private test'})
        loose = attachments.create({'name': 'Synthetic loose attachment'})
        with self.assertRaises(AccessError), self.env.cr.savepoint():
            loose.write({'res_model': row._name, 'res_id': row.id})
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_marine_safety')])._update_translations(filter_lang='ar_001')
        model = self.model.with_user(self.reviewer).with_context(lang='ar_001')
        arch = model.get_view(self.env.ref('mg_marine_safety.safety_event_form').id, 'form')['arch']
        self.assertIn('تأكيد استلام البلاغ', arch)

    def test_bilingual_safety_receipt_search_is_not_an_investigation(self):
        first = self._file()
        received = self._file()
        received.with_user(self.reviewer).action_acknowledge()
        hidden = self._file(vessel_id=self.hidden.id)
        action = self.env.ref('mg_marine_safety.action_safety_events')
        search = self.env.ref('mg_marine_safety.safety_event_search')
        self.assertEqual(action.search_view_id, search)
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_marine_safety')])._update_translations(filter_lang='ar_001')
        for lang, title in [('ar_001', 'بانتظار تأكيد الاستلام'), ('en_US', 'Awaiting receipt acknowledgement')]:
            scope = self.model.with_user(self.restricted).with_context(lang=lang)
            filters = etree.fromstring(scope.get_view(search.id, 'search')['arch'])
            awaiting = filters.xpath("//filter[@name='awaiting_acknowledgement']")[0]
            self.assertEqual(awaiting.get('string'), title)
            hit = scope.search(safe_eval(awaiting.get('domain')) + [('id', 'in', (first | received | hidden).ids)])
            self.assertEqual(hit.ids, first.ids)
            form = scope.get_view(self.env.ref('mg_marine_safety.safety_event_form').id, 'form')['arch']
            self.assertIn('ولا يُغلق التحقيق' if lang == 'ar_001' else 'does not close an investigation', form)
