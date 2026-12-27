from psycopg2 import IntegrityError
from odoo import Command, fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, tagged
from odoo.addons.mg_voyage_control.tests.common import VoyageFixture

MODULE = 'mg_voyage_intercompany_check'


@tagged('post_install', '-at_install')
class TestIntercompanyCheck(VoyageFixture, TransactionCase):
    def setUp(self):
        super().setUp()
        self.group = self.env.ref(MODULE + '.group_intercompany_reviewer')
        self.manager.write({'company_ids': [Command.link(self.foreign_company.id)],
                            'group_ids': [Command.link(self.group.id)]})
        self.maker.group_ids += self.group
        plan = self.env['account.analytic.plan'].create({'name': 'Synthetic intercompany plan'})
        self.analytic = self.env['account.analytic.account'].create({
            'name': 'Synthetic voyage only', 'plan_id': plan.id, 'company_id': self.company.id,
        })
        self.voy = self._voyage(analytic_account_id=self.analytic.id)

    def _document(self, seller=True, amount=120, reference=None, posted=True, currency=None):
        company, other = ((self.company, self.foreign_company) if seller else
                          (self.foreign_company, self.company))
        native = self.env['account.account'].with_company(company)
        term = native.search([('code', '=', 'IC110' if seller else 'IC210')], limit=1)
        if not term:
            term = native.create({
                'name': 'Synthetic intercompany due', 'code': 'IC110' if seller else 'IC210',
                'account_type': 'asset_receivable' if seller else 'liability_payable', 'reconcile': True,
                'company_ids': [Command.set(company.ids)],
            })
        p = other.partner_id
        p.with_company(company).write({'property_account_receivable_id' if seller else 'property_account_payable_id': term.id})
        code = 'IC400' if seller else 'IC500'
        cost = native.search([('code', '=', code)], limit=1) or native.create({
            'name': 'Synthetic service', 'code': code, 'account_type': 'income' if seller else 'expense',
            'company_ids': [Command.set(company.ids)],
        })
        journals = self.env['account.journal'].with_company(company)
        journal = journals.search([('company_id', '=', company.id), ('code', '=', 'ICT')], limit=1) or journals.create({
            'name': 'Synthetic native intercompany', 'code': 'ICT',
            'type': 'sale' if seller else 'purchase', 'default_account_id': cost.id,
        })
        inv = self.env['account.move'].with_company(company).create({
            'move_type': 'out_invoice' if seller else 'in_invoice', 'partner_id': p.id,
            'invoice_date': fields.Date.today(), 'journal_id': journal.id,
            'currency_id': (currency or company.currency_id).id,
            'ref': reference,
            'invoice_line_ids': [Command.create({'name': 'Synthetic voyage service', 'quantity': 1,
                                                  'price_unit': amount, 'account_id': cost.id,
                                                  'analytic_distribution': {str(self.analytic.id): 100} if seller else {}})],
        })
        if posted:
            inv.action_post()
        return inv

    def _pair(self, seller, buyer, user=None, sel=None, **extra):
        return self.env['mg.voyage.intercompany.invoice'].with_user(user or self.manager).with_context(
            allowed_company_ids=sel or (self.company | self.foreign_company).ids).create({
                'voyage_id': self.voy.id, 'seller_company_id': self.company.id,
                'buyer_company_id': self.foreign_company.id,
                'seller_invoice_id': seller.id, 'buyer_bill_id': buyer.id,
                **extra,
            })

    def test_origins_agree_and_neither_invoice_is_duplicated(self):
        seller = self._document()
        vendor = self._document(seller=False, reference=seller.name)
        count = self.env['account.move'].search_count([])
        pair = self._pair(seller, vendor)
        self.assertEqual(pair.status, 'matched')
        self.assertEqual(pair.total_difference, 0)
        self.assertEqual(count, self.env['account.move'].search_count([]))
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self._pair(seller, vendor)
        with self.assertRaises(AccessError):
            pair.write({'seller_invoice_id': vendor.id})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._pair(seller, vendor, status='matched')

    def test_requires_both_entities_and_owner_scope(self):
        seller = self._document()
        vendor = self._document(seller=False, reference=seller.name)
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._pair(seller, vendor, user=self.maker, sel=self.company.ids)
        pair = self._pair(seller, vendor)
        restricted = pair.with_user(self.manager).with_context(allowed_company_ids=self.company.ids)
        self.assertFalse(restricted.search([('id', '=', pair.id)]))
        with self.assertRaises(AccessError):
            restricted.read(['seller_invoice_id', 'buyer_bill_id'])

    def test_draft_and_amount_difference_then_reversal(self):
        seller = self._document()
        vendor = self._document(seller=False, amount=130, reference=seller.name, posted=False)
        pair = self._pair(seller, vendor)
        self.assertEqual(pair.status, 'pending')
        vendor.action_post()
        pair.invalidate_recordset(['status', 'total_difference'])
        self.assertEqual((pair.status, pair.total_difference), ('amount', 10))
        credit = seller._reverse_moves([{'invoice_date': fields.Date.today()}])
        credit.action_post()
        pair.invalidate_recordset(['status', 'show_amounts'])
        self.assertEqual(pair.status, 'reversed')
        self.assertFalse(pair.show_amounts)

    def test_reference_and_currency_mismatches(self):
        seller = self._document()
        vendor = self._document(seller=False, reference='Wrong original reference')
        self.assertEqual(self._pair(seller, vendor).status, 'reference')
        foreign = self.env.ref('base.EUR')
        if foreign == self.company.currency_id:
            foreign = self.env.ref('base.USD')
        foreign.active = True
        seller = self._document()
        vendor = self._document(seller=False, reference=seller.name, currency=foreign)
        pair = self._pair(seller, vendor)
        self.assertEqual(pair.status, 'currency')
        self.assertFalse(pair.show_amounts)

    def test_bilingual_review_form(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_' + MODULE)._update_translations(filter_lang='ar_001')
        model = self._as(self.env['mg.voyage.intercompany.invoice'], self.manager)
        view = self.env.ref(MODULE + '.intercompany_form')
        self.assertIn('مطابقة الفواتير بين الشركات', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Intercompany invoice check', model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])
        self.assertIn('مستند الشركة مقدّمة الخدمة', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Difference is recipient bill minus provider invoice', model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])
