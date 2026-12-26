from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.addons.mg_voyage_settlement_evidence.tests.test_settlement import TestVoyageSettlement


@tagged('post_install', '-at_install')
class TestExceptionIndicators(TestVoyageSettlement):
    def test_delivery_counts_and_drilldown(self):
        shipment = self._cargo_shipment()
        voyage = self._cargo_voyage(shipment=shipment)
        unrelated = self._cargo_shipment()
        self.assertEqual((voyage.mg_kpi_delivery_open, voyage.mg_kpi_delivery_uncontrolled), (1, 1))
        action = voyage.action_mg_kpi_delivery_open()
        self.assertEqual(self._as(shipment).search(action['domain']), shipment)
        self.assertNotIn(unrelated.id, self._as(shipment).search(action['domain']).ids)
        self.assertTrue(voyage.action_mg_kpi_delivery_uncontrolled()['domain'])

    def test_finance_uses_native_document_state_and_checks_access(self):
        voyage = self._voyage(analytic_account_id=self.analytic.id)
        invoice = self._bill(outgoing=True)
        evidence = self._link(voyage, invoice, 'freight')
        reviewer = self._as(voyage, self.manager)
        self.assertTrue(reviewer.mg_kpi_finance_visible)
        self.assertEqual((reviewer.mg_kpi_finance_total, reviewer.mg_kpi_finance_open), (1, 1))
        action = reviewer.action_mg_kpi_finance_open()
        self.assertEqual(self._as(evidence, self.manager).search(action['domain']), evidence)
        bank = self._bank_match(invoice, 1250)
        self.env['account.bank.statement'].with_company(self.company).create({
            'name': 'Synthetic review statement', 'balance_start': 0, 'balance_end_real': 1250,
            'line_ids': [Command.set(bank.ids)],
        })
        evidence.invalidate_recordset(['state', 'statement_line_ids'])
        reviewer.invalidate_recordset(['mg_kpi_finance_visible', 'mg_kpi_finance_total', 'mg_kpi_finance_open'])
        self.assertEqual((reviewer.mg_kpi_finance_total, reviewer.mg_kpi_finance_open), (1, 0))
        self.assertFalse(self._as(evidence, self.manager).search(
            reviewer.action_mg_kpi_finance_open()['domain']))
        self.maker.group_ids -= self.env.ref('mg_voyage_settlement_evidence.group_voyage_settlement')
        with self.assertRaises(AccessError):
            self._as(voyage, self.maker).action_mg_kpi_finance_open()
        foreign = self.env['mg.voyage'].with_user(self.env.ref('base.public_user')).browse(voyage.id)
        with self.assertRaises(AccessError):
            foreign.action_mg_kpi_delivery_open()
        with self.assertRaises(AccessError):
            foreign.action_mg_kpi_finance_open()

    def test_arabic_view(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_voyage_exception_kpis')._update_translations(filter_lang='ar_001')
        model = self._as(self.env['mg.voyage'], self.manager)
        view = self.env.ref('mg_voyage.voyage_form')
        self.assertIn('استثناءات التسليم', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])

    def test_exception_report_renders_in_both_languages(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_voyage_exception_kpis')._update_translations(filter_lang='ar_001')
        shipment = self._cargo_shipment()
        voyage = self._cargo_voyage(shipment=shipment)
        unrelated = self._cargo_shipment()
        report_model = self._as(self.env['report.mg_voyage_exception_kpis.voyage_exception_report'], self.manager)
        sections = report_model._get_report_values(voyage.ids)['sections']
        self.assertEqual(sections[0]['open_shipments'].ids, shipment.ids)
        self.assertNotIn(unrelated.id, sections[0]['uncontrolled'].ids)
        report = self._as(self.env['ir.actions.report'], self.manager)
        ref = 'mg_voyage_exception_kpis.action_exception_report'
        for lang, direction, heading in (
            ('en_US', 'ltr', 'Voyage delivery exception report'),
            ('ar_001', 'rtl', 'تقرير استثناءات تسليم الرحلة'),
        ):
            html, kind = report.with_context(lang=lang)._render_qweb_html(ref, voyage.ids)
            self.assertEqual(kind, 'html')
            self.assertIn(f'dir="{direction}"', html.decode())
            self.assertIn(heading, html.decode())
            self.assertIn(shipment.display_name, html.decode())
        foreign = report.with_user(self.env.ref('base.public_user'))
        with self.assertRaises(AccessError):
            foreign._render_qweb_html(ref, voyage.ids)
        other_voyage = self._cargo_voyage(shipment=unrelated, vessel_id=self.vessel_b.id)
        with self.assertRaises(AccessError):
            self._as(report, self.scoped)._render_qweb_html(ref, other_voyage.ids)
