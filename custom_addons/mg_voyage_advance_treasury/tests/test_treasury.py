from odoo import Command
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.addons.mg_port_agency.tests.test_agency import TestAgency

MODULE = 'mg_voyage_advance_treasury'


@tagged('post_install', '-at_install')
class TestAdvanceTreasury(TestAgency):
    def _native_advance(self, pda):
        payment = self._native_payment()
        if not payment.journal_id.suspense_account_id:
            payment.journal_id.suspense_account_id = self.env['account.account'].with_company(self.company).create({
                'name': 'Synthetic statement suspense', 'code': 'MGASUSP',
                'account_type': 'asset_current', 'reconcile': True,
                'company_ids': [Command.set(self.company.ids)],
            })
        ref = self._as(self.env['mg.port.agent.advance'], self.manager).create({
            'pda_id': pda.id, 'payment_id': payment.id, 'reference_reason': 'Synthetic agency advance'})
        return payment, ref

    def _read(self, ref):
        ref.invalidate_recordset(['mg_bank_evidence_state', 'mg_application_state', 'mg_statement_ids',
                                  'mg_applied_amount', 'mg_unapplied_amount', 'mg_applied_bill_ids'])
        return ref.mg_bank_evidence_state, ref.mg_application_state, ref.mg_applied_amount, ref.mg_unapplied_amount

    def _match_bank(self, payment, amount):
        tx = self.env['account.bank.statement.line'].with_company(self.company).create({
            'payment_ref': 'Synthetic bank debit', 'journal_id': payment.journal_id.id,
            'partner_id': self.agent.id, 'amount': -amount,
        })
        liquidity, __, ___ = payment._seek_for_lines()
        suspense = tx._seek_for_lines()[1]
        suspense.account_id = liquidity.account_id
        (suspense | liquidity).reconcile()
        return tx

    def _statement(self, transactions, total=30):
        return self.env['account.bank.statement'].with_company(self.company).create({
            'name': 'Synthetic checked statement', 'balance_start': 300,
            'balance_end_real': 300 - total, 'line_ids': [Command.set(transactions.ids)],
        })

    def _apply(self, payment, bill):
        payable = (payment.move_id | bill).line_ids.filtered(lambda line: line.account_id == self.payable)
        payable.filtered(lambda row: not row.reconciled).reconcile()

    def test_registration_no_bank_and_partial_then_full_bill_application(self):
        fda = self._fda(approve=True)
        payment, ref = self._native_advance(fda.pda_id)
        self.assertEqual(self._read(ref), ('unverified', 'unused', 0, 30))
        before = self.env['account.move'].search_count([('company_id', '=', self.company.id)])
        self.assertFalse(ref.mg_statement_ids)
        self.assertEqual(before, self.env['account.move'].search_count([('company_id', '=', self.company.id)]))
        tx = self._match_bank(payment, 30)
        self.assertTrue(tx.is_reconciled)
        self.assertEqual(self._read(ref), ('unverified', 'unused', 0, 30))
        statement = self._statement(tx)
        self.assertTrue(statement.is_complete and statement.is_valid)
        self.assertEqual(self._read(ref), ('matched', 'unused', 0, 30))
        self.assertEqual(ref.mg_statement_ids, tx)

        a = self._native_bill(amount=10)
        b = self._native_bill(amount=90)
        self._bill_reference(fda, a)
        self._bill_reference(fda, b)
        self._apply(payment, a)
        self.assertEqual(self._read(ref), ('matched', 'partial', 10, 20))
        self._apply(payment, b)
        self.assertEqual(self._read(ref), ('matched', 'complete', 30, 0))
        self.assertEqual(ref.mg_applied_bill_ids, a | b)
        self.assertEqual(b.amount_residual, 70)
        self.assertFalse(ref.snapshot['bank_execution_certified'])

    def test_unmatched_bank_or_other_claim_does_not_certify_treasury(self):
        fda = self._fda(approve=True)
        payment, ref = self._native_advance(fda.pda_id)
        tx = self._match_bank(payment, 30)
        self._statement(tx)
        other = self._native_bill(amount=30)
        self._apply(payment, other)
        self.assertEqual(self._read(ref), ('matched', 'review', 0, 0))
        self.assertFalse(ref.mg_applied_bill_ids)
        tx.move_id.line_ids.filtered(lambda l: l.account_id ==
                                     payment.outstanding_account_id).remove_move_reconcile()
        self.assertEqual(self._read(ref), ('unverified', 'review', 0, 0))

    def test_action_scope_and_bilingual_advance(self):
        pda = self._pda(approve=True)
        _payment, ref = self._native_advance(pda)
        voyage = pda.port_call_id.voyage_id
        action = self._as(voyage, self.manager).action_mg_treasury_advances()
        self.assertEqual(self._as(ref, self.manager).search(action['domain']), ref)
        with self.assertRaises(AccessError):
            voyage.with_user(self.env.ref('base.public_user')).action_mg_treasury_advances()
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_' + MODULE)._update_translations(filter_lang='ar_001')
        model = self._as(ref, self.manager)
        view = self.env.ref(MODULE + '.advance_treasury_form')
        self.assertIn('أدلة خزينة سلفة الوكيل', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Agent advance treasury evidence', model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])
        self.assertIn('دليل الخصم البنكي هو سطر كشف الحساب المطابق', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Bill application uses the posted supplier bills', model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])
