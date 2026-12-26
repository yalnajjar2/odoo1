from psycopg2 import IntegrityError
from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.addons.mg_voyage_settlement_evidence.tests.test_settlement import TestVoyageSettlement

MODULE = 'mg_voyage_purchase_exposure'


@tagged('post_install', '-at_install')
class TestVoyagePurchaseExposure(TestVoyageSettlement):
    def setUp(self):
        super().setUp()
        self.manager.group_ids += self.env.ref(MODULE + '.group_exposure')
        self.product_service = self.env['product.product'].with_company(self.company).create({
            'name': 'Synthetic maritime supplies', 'type': 'service',
            'purchase_method': 'purchase', 'supplier_taxes_id': [Command.clear()],
            'property_account_expense_id': self.expense.id,
        })

    def _new_scope(self, voyage=None):
        voyage = voyage or self._voyage(analytic_account_id=self.analytic.id)
        return self._as(self.env['mg.voyage.purchase.exposure'], self.manager).create({
            'voyage_id': voyage.id, 'budget_reference': 'SYNTH-BUDGET-1', 'budget_limit': 1500,
        })

    def _order_line(self, total=1000, confirm=True, order_currency=None):
        order = self.env['purchase.order'].with_company(self.company).create({
            'partner_id': self.agent.id,
            'currency_id': (order_currency or self.company.currency_id).id,
            'order_line': [Command.create({
                'name': 'Synthetic purchase service', 'product_id': self.product_service.id,
                'product_qty': 10, 'price_unit': total/10, 'date_planned': fields.Datetime.now(),
                'tax_ids': [Command.clear()], 'analytic_distribution': {str(self.analytic.id): 100},
            })],
        })
        if confirm:
            order.button_confirm()
            self.assertEqual(order.state, 'purchase')
        return order.order_line

    def _ref(self, scope, line):
        return self._as(self.env['mg.voyage.purchase.exposure.line'], self.manager).create({
            'scope_id': scope.id, 'purchase_line_id': line.id,
        })

    def _linked_bill(self, line, amount, posted=True, refund=False, reversal_of=None):
        doc = self.env['account.move'].with_company(self.company).create({
            'move_type': 'in_refund' if refund else 'in_invoice',
            'partner_id': self.agent.id,
            'journal_id': self.purchase.id, 'currency_id': line.order_id.currency_id.id,
            'invoice_date': fields.Date.today(),
            'reversed_entry_id': reversal_of.id if reversal_of else False,
            'invoice_line_ids': [Command.create({
                'name': 'Synthetic native supplier line', 'quantity': 1, 'price_unit': amount,
                'account_id': self.expense.id, 'purchase_line_id': line.id,
                'analytic_distribution': {str(self.analytic.id): 100},
            })],
        })
        if posted:
            doc.action_post()
        return doc

    def _totals(self, scope):
        scope.invalidate_recordset(['state', 'posted_billed_amount', 'open_commitment',
                                    'exposure_amount', 'remaining_budget', 'blocker'])
        self.assertEqual(scope.state, 'ready', scope.blocker)
        return (scope.posted_billed_amount, scope.open_commitment, scope.exposure_amount, scope.remaining_budget)

    def test_commitment_and_partial_invoice_without_double_count(self):
        scope = self._new_scope()
        item = self._order_line()
        self._ref(scope, item)
        self.assertEqual(self._totals(scope), (0, 1000, 1000, 500))
        bill = self._linked_bill(item, 400, posted=False)
        self.assertEqual(self._totals(scope), (0, 1000, 1000, 500))
        bill.action_post()
        self.assertEqual(self._totals(scope), (400, 600, 1000, 500))
        self._linked_bill(item, 80, refund=True, reversal_of=bill)
        self.assertEqual(self._totals(scope), (320, 680, 1000, 500))
        self.assertEqual(bill.state, 'posted')

    def test_draft_and_overrun_are_separate(self):
        scope = self._new_scope()
        item = self._order_line(total=1600, confirm=False)
        self._ref(scope, item)
        self.assertEqual(self._totals(scope), (0, 0, 0, 1500))
        item.order_id.button_confirm()
        self.assertEqual(self._totals(scope), (0, 1600, 1600, -100))
        self.assertTrue(scope.has_overrun)
        item.order_id.button_cancel()
        self.assertEqual(self._totals(scope), (0, 0, 0, 1500))

    def test_duplicate_source_and_unlinked_credit_are_detected(self):
        scope = self._new_scope()
        item = self._order_line()
        self._ref(scope, item)
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self._ref(scope, item)
        bill = self._linked_bill(item, 400)
        credit = bill._reverse_moves([{'invoice_date': fields.Date.today()}])
        credit.invoice_line_ids.write({'purchase_line_id': False})
        credit.action_post()
        self.assertFalse(credit.invoice_line_ids.purchase_line_id)
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_voyage_purchase_exposure')._update_translations(filter_lang='ar_001')
        for lang, reason in (
            ('en_US', 'original purchase line link'),
            ('ar_001', 'غير مربوط ببند أمر الشراء الأصلي'),
        ):
            with self.subTest(lang=lang):
                localized = scope.with_context(lang=lang)
                localized.invalidate_recordset(['state', 'blocker'])
                self.assertEqual(localized.state, 'blocked')
                self.assertIn(reason, localized.blocker)
        with self.assertRaises(AccessError):
            scope.write({'budget_limit': 7000})

    def test_bilingual_and_scope_visible_to_reviewer(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_' + MODULE)._update_translations(filter_lang='ar_001')
        model = self._as(self.env['mg.voyage.purchase.exposure'], self.manager)
        view = self.env.ref(MODULE + '.exposure_form')
        self.assertIn('التعرّض المالي لمشتريات الرحلة', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Voyage purchase exposure', model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])
        v = self._voyage(analytic_account_id=self.analytic.id, vessel_id=self.vessel_b.id)
        scope = self._new_scope(v)
        self.scoped.group_ids += self.env.ref(MODULE + '.group_exposure')
        self.assertFalse(self._as(scope, self.scoped).search([('id', '=', scope.id)]))

    def test_foreign_order_converts_at_native_rate_and_bills_use_posted_balance(self):
        foreign = self.env.ref('base.EUR')
        if foreign == self.company.currency_id:
            foreign = self.env.ref('base.USD')
        foreign.active = True
        self.env['res.currency.rate'].create({
            'name': fields.Date.today(), 'rate': 0.5,
            'currency_id': foreign.id, 'company_id': self.company.id,
        })
        scope = self._new_scope()
        item = self._order_line(total=1000, order_currency=foreign)
        self._ref(scope, item)
        approval_date = fields.Date.to_date(item.order_id.date_approve)
        expected_po = foreign._convert(1000, self.company.currency_id, self.company, approval_date)
        expected_open = foreign._convert(700, self.company.currency_id, self.company, approval_date)
        bill = self._linked_bill(item, 300)
        posted_balance = sum(bill.invoice_line_ids.mapped('balance'))
        net, commitment, exposure, _remaining = self._totals(scope)
        self.assertEqual(scope.approved_order_value, expected_po)
        self.assertEqual(net, posted_balance)
        self.assertEqual(commitment, expected_open)
        self.assertEqual(exposure, self.company.currency_id.round(posted_balance + expected_open))

    def test_excess_billing_and_credit_restore_only_remaining_commitment(self):
        scope = self._new_scope()
        line = self._order_line(total=1000)
        self._ref(scope, line)
        self.assertEqual(self._totals(scope), (0, 1000, 1000, 500))

        # A bill on an unscoped order is not actual exposure for this voyage.
        unrelated = self._order_line(total=250)
        self._linked_bill(unrelated, 250)
        first = self._linked_bill(line, 700)
        excess = self._linked_bill(line, 400, posted=False)
        self.assertEqual(self._totals(scope), (700, 300, 1000, 500))
        excess.action_post()
        self.assertEqual(self._totals(scope), (1100, 0, 1100, 400))

        credit = self._linked_bill(line, 150, posted=False, refund=True, reversal_of=excess)
        self.assertEqual(self._totals(scope), (1100, 0, 1100, 400))
        credit.action_post()
        self.assertEqual(self._totals(scope), (950, 50, 1000, 500))
        self.assertEqual(scope.approved_order_value, 1000)
        self.assertEqual(first.state, 'posted')
        self.assertEqual(credit.reversed_entry_id, excess)
