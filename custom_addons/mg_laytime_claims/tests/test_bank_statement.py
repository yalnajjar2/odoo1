from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.addons.account.tests.common import AccountTestInvoicingCommon


@tagged('post_install', '-at_install')
class TestNativeBankStatement(AccountTestInvoicingCommon):

    def test_claim_revision_not_a_public_default_or_write(self):
        Move = self.env['account.move']
        Statement = self.env['account.bank.statement.line']
        entry = {'journal_id': self.company_data['default_journal_misc'].id}
        bank = {'journal_id': self.inbound_payment_method_line.journal_id.id,
                'payment_ref': 'Revision guard test', 'amount': 10}
        for Model, vals in ((Move, entry), (Statement, bank)):
            for marker in (0, 7):
                with self.assertRaises(AccessError), self.cr.savepoint():
                    Model.create(dict(vals, mg_claim_revision=marker))
                with self.assertRaises(AccessError), self.cr.savepoint():
                    Model.with_context(default_mg_claim_revision=marker).create(vals)
            rec = Model.create(vals)
            if Model == Move:
                self.assertEqual(rec.mg_claim_revision, 0)
            revision = rec.mg_claim_revision
            with self.assertRaises(AccessError), self.cr.savepoint():
                rec.write({'mg_claim_revision': revision + 1})
            self.assertEqual(rec.mg_claim_revision, revision)

