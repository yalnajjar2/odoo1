from datetime import timedelta

from lxml import etree

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_voyage_settlement_evidence.tests.test_settlement import TestVoyageSettlement

MODULE = 'mg_voyage_financial_close'


@tagged('post_install', '-at_install')
class TestFinancialClose(TestVoyageSettlement):
    def setUp(self):
        super().setUp()
        self.approver.group_ids += self.env.ref(MODULE + '.group_close_approver')
        self.manager.group_ids += self.env.ref(MODULE + '.group_close_approver')

    def _review(self, voyage, **more):
        return self._as(self.env['mg.voyage.financial.close'], self.maker).create({
            'voyage_id': voyage.id, 'policy_reference': 'SYNTH-FIN-01',
            'review_note': 'Synthetic scoped and explicitly selected documents. Not company policy.',
            'require_freight': True, 'require_port': True,
            'require_fuel': True, 'require_crew': True, **more
        })

    def _seed_close(self, split=False):
        voyage, fda = self._complete_same_voyage(split=split)
        sale = self._bill(outgoing=True)
        port = self._bill()
        fuel = self._bill(amount=40)
        crew = self._bill(amount=60)
        port_ref = self._bill_reference(fda, port)
        self._link(voyage, sale, 'freight')
        self._link(voyage, port, 'port', port_ref)
        self._link(voyage, fuel, 'fuel')
        self._link(voyage, crew, 'crew')
        first = self._bank_match(sale, 750)
        second = self._bank_match(sale, 500)
        port_cash = self._bank_match(port, -100)
        fuel_cash = self._bank_match(fuel, -40)
        crew_cash = self._bank_match(crew, -60)
        st = self.env['account.bank.statement'].with_company(self.company).create({
            'name': 'Synthetic financial close bank statement', 'balance_start': 0, 'balance_end_real': 1050,
            'line_ids': [Command.set((first | second | port_cash | fuel_cash | crew_cash).ids)],
        })
        self.assertTrue(st.is_complete and st.is_valid)
        return voyage, second

    def _admin_close(self, voyage):
        voyage.write({'financial_review_note': 'Synthetic original evidence reviewed administratively',
                      'close_note': 'Synthetic administrative close only'})
        voyage.action_financial_review()
        self._as(voyage, self.manager).action_close()

    def test_financial_scope_approves_separately_then_unmatch_invalidates(self):
        voyage, transaction = self._seed_close()
        record = self._review(voyage)
        approve = self._as(record, self.approver)
        with self.assertRaises(UserError), self.cr.savepoint():
            approve.action_approve_close()
        self._admin_close(voyage)
        with self.assertRaises(AccessError), self.cr.savepoint():
            record.action_approve_close()
        self.maker.group_ids += self.env.ref(MODULE + '.group_close_approver')
        with self.assertRaises(AccessError), self.cr.savepoint():
            record.action_approve_close()
        count = self.env['account.move'].search_count([('company_id', '=', self.company.id)])
        self.assertTrue(approve.action_approve_close())
        self.assertEqual(count, self.env['account.move'].search_count([('company_id', '=', self.company.id)]))
        self.assertEqual(approve.approver_id, self.approver)
        self.assertEqual(approve.review_status, 'current')
        captured = approve.evidence_snapshot
        self.assertEqual(captured['scope'], 'configured_document_review')
        self.assertEqual(len(captured['documents']), 4)
        self.assertEqual(len(captured['shipments']), 1)
        with self.assertRaises(AccessError):
            approve.write({'evidence_snapshot': {'forged': True}})
        with self.assertRaises(AccessError):
            approve.write({'policy_reference': 'replace policy after approval'})
        transaction.move_id.line_ids.filtered(
            lambda line: line.account_id == self.receivable).remove_move_reconcile()
        approve.invalidate_recordset(['review_status', 'review_message'])
        self.assertEqual(approve.review_status, 'blocked')
        self.assertEqual(approve.evidence_snapshot, captured)
        self.assertEqual(approve.record_state, 'approved')
        self.assertEqual(voyage.state, 'closed')
        sales = self.env['mg.voyage.settlement.document'].search([
            ('voyage_id', '=', voyage.id), ('category', '=', 'freight')], limit=1)
        (transaction.move_id | sales.invoice_id).line_ids.filtered(
            lambda line: line.account_id == self.receivable and not line.reconciled).reconcile()
        approve.invalidate_recordset(['review_status', 'review_message'])
        self.assertEqual(self._state(sales), 'matched')
        self.assertEqual(approve.review_status, 'blocked')
        self.assertEqual(approve.evidence_snapshot, captured)

    def test_missing_explicit_class_blocks_financial_close(self):
        voyage, _transaction = self._seed_close()
        self._admin_close(voyage)
        review = self._review(voyage, require_insurance=True)
        self.env['res.lang']._activate_lang('ar_001')
        for module in (MODULE, 'mg_voyage_settlement_evidence'):
            self.env.ref('base.module_' + module)._update_translations(filter_lang='ar_001')
        self.approver.lang = 'ar_001'
        action = self._as(review, self.approver)
        for context, expected in (
            ({'lang': None}, 'فئات محاسبية مطلوبة لم تُستوفَ: تكلفة التأمين.'),
            ({'lang': 'en_US'}, 'Missing required accounting classes: Insurance cost.'),
            ({'lang': 'ar_001'}, 'فئات محاسبية مطلوبة لم تُستوفَ: تكلفة التأمين.'),
        ):
            with self.subTest(context=context):
                with self.assertRaises(UserError) as error, self.cr.savepoint():
                    action.with_context(**context).action_approve_close()
                self.assertEqual(str(error.exception), expected)
        self.assertEqual(review.record_state, 'draft')
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._review(voyage, record_state='approved')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._as(review).create({
                'voyage_id': voyage.id, 'policy_reference': 'SYNTH-02',
                'review_note': 'No approval criteria selected.',
            })

    def test_bilingual_close_form(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_' + MODULE)._update_translations(filter_lang='ar_001')
        model = self._as(self.env['mg.voyage.financial.close'], self.approver)
        view = self.env.ref(MODULE + '.financial_close_form')
        self.assertIn('مراجعة الإقفال المالي للرحلة', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Voyage financial close review', model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])
        for lang, label in (
            ('ar_001', 'المستندات التي تمنع الاعتماد'),
            ('en_US', 'Documents blocking approval'),
        ):
            arch = etree.fromstring(model.with_context(lang=lang).get_view(view.id, 'form')['arch'])
            groups = arch.xpath('//group[field[@name="document_exceptions"]]')
            self.assertEqual(len(groups), 1)
            self.assertEqual(groups[0].get('string'), label)
            self.assertEqual(groups[0].get('invisible'), 'not document_exceptions')

    def test_document_exceptions_are_specific_and_finance_only(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_' + MODULE)._update_translations(filter_lang='ar_001')
        voyage = self._voyage(analytic_account_id=self.analytic.id)
        invoice = self._bill()
        backup = self._bill()
        self._link(voyage, invoice, 'fuel')
        self._link(voyage, backup, 'crew')
        unverified = self._bill(amount=30)
        self._link(voyage, unverified, 'fuel')
        self._bank_match(unverified, -30)
        self.assertEqual(unverified.amount_residual, 0)
        unrelated = self._bill()
        self._link(self._voyage(analytic_account_id=self.analytic.id), unrelated, 'fuel')
        review = self._review(voyage)
        initial = review.with_context(lang='en_US').document_exceptions
        self.assertIn('open balance', initial)
        self.assertIn('no current bank reconciliation evidence', initial)
        reversal = invoice._reverse_moves([{'invoice_date': invoice.invoice_date}])
        reversal.action_post()
        review.invalidate_recordset(['document_exceptions'])
        for lang, reason in (('en_US', 'A posted reversal exists.'),
                             ('ar_001', 'يوجد قيد عكسي مرحّل.')):
            detail = review.with_context(lang=lang).document_exceptions
            self.assertIn(reason, detail)
            self.assertIn(invoice.name, detail)
            self.assertIn(backup.name, detail)
            self.assertNotIn(unrelated.name, detail)
        public = self.env.ref('base.public_user')
        with self.assertRaises(AccessError):
            review.with_user(public).read(['document_exceptions'])
        with self.assertRaises(AccessError):
            review.with_user(public)._linked_close_documents()
        self.maker.group_ids -= self.env.ref('mg_voyage_settlement_evidence.group_voyage_settlement')
        with self.assertRaises(AccessError):
            self._as(review, self.maker).read(['document_exceptions'])


    def test_close_reviews_intersect_vessel_and_active_company_scope(self):
        own = self._review(self._voyage(with_legs=False, with_cargo=False))
        other_vessel = self._review(self._voyage(
            with_legs=False, with_cargo=False, vessel_id=self.vessel_b.id))
        self.approver.write({
            "group_ids": [Command.link(self.env.ref(
                "mg_maritime_security.group_vessel_restricted").id)],
            "mg_allowed_vessel_ids": [Command.set(self.vessel.ids)],
            "company_ids": [Command.link(self.foreign_company.id)],
        })
        model = self._as(self.env[own._name], self.approver)
        self.assertFalse(model.env.user.has_group("mg_maritime_security.group_fleet_wide"))
        scope = [("id", "in", (own | other_vessel).ids)]
        self.assertEqual(model.search(scope).ids, own.ids)
        self.assertEqual(
            model.browse(own.id).read(["policy_reference"])[0]["policy_reference"],
            "SYNTH-FIN-01",
        )
        with self.assertRaises(AccessError), self.cr.savepoint():
            model.browse(other_vessel.id).read(["policy_reference"])
        switched = model.with_context(allowed_company_ids=self.foreign_company.ids)
        self.assertFalse(switched.search(scope))
        with self.assertRaises(AccessError), self.cr.savepoint():
            switched.browse(own.id).read(["policy_reference"])

    def test_contractual_split_review_does_not_close_shipment_and_void_invalidates(self):
        self.manager.group_ids += self.env.ref('mg_maritime_delivery_evidence.group_delivery_reviewer')
        voyage, _transaction = self._seed_close(split=True)
        shipment = voyage.cargo_ids.shipment_id
        other_allocation = shipment.cargo_allocation_ids - voyage.cargo_ids
        receipt = self.env['mg.maritime.delivery.receipt'].search([('shipment_id', '=', shipment.id)])
        self.assertEqual((receipt.quantity, shipment.state), (12, 'in_transit'))
        self._admin_close(voyage)
        opt_in = {'use_contractual_delivery': True, 'contractual_scope_reference': 'SYNTH-12-8',
                  'contractual_scope_until': fields.Date.today() + timedelta(days=1)}
        with self.assertRaisesRegex(UserError, 'Each linked shipment'), self.cr.savepoint():
            self._as(self._review(voyage), self.approver).action_approve_close()
        expired = self._review(voyage, **dict(opt_in, contractual_scope_until=fields.Date.today() - timedelta(days=1)))
        with self.assertRaisesRegex(UserError, 'current, documented authorization'), self.cr.savepoint():
            self._as(expired, self.approver).action_approve_close()
        review = self._as(self._review(voyage, **opt_in), self.approver)
        with self.assertRaisesRegex(UserError, 'Every current cargo allocation'), self.cr.savepoint():
            review.action_approve_close()

        def quota(allocation, quantity):
            row = self._as(self.env['mg.maritime.delivery.quota']).create({
                'cargo_id': allocation.id, 'shipment_id': shipment.id, 'line_id': receipt.line_id.id,
                'uom_id': receipt.uom_id.id, 'quantity': quantity,
                'contract_reference': 'SYNTH-CUSTODY-001', 'responsibility_clause': 'Final delivery clause 4',
            })
            self._as(row, self.approver).action_approve()
            return row

        a_quota = quota(voyage.cargo_ids, 12)
        b_quota = quota(other_allocation, 8)
        with self.assertRaisesRegex(UserError, 'do not fully cover'), self.cr.savepoint():
            review.action_approve_close()
        attribution = self._as(self.env['mg.maritime.delivery.attribution']).create({
            'quota_id': a_quota.id, 'receipt_id': receipt.id, 'quantity': 12,
        })
        self._as(attribution, self.manager).action_approve()
        move_count = self.env['account.move'].search_count([('company_id', '=', self.company.id)])
        self.assertTrue(review.action_approve_close())
        snapshot = review.evidence_snapshot
        self.assertEqual(snapshot['scope'], 'configured_contractual_delivery_review')
        self.assertEqual([row['quota_id'] for row in snapshot['shipments']['allocations']], a_quota.ids)
        self.assertFalse(self.env[attribution._name].search([('quota_id', '=', b_quota.id)]))
        self.assertEqual(review.review_status, 'current')
        self.assertEqual(shipment.state, 'in_transit')
        self.assertEqual(self.env['account.move'].search_count([('company_id', '=', self.company.id)]), move_count)
        self._as(attribution, self.approver).action_void('Synthetic supporting attribution withdrawn')
        review.invalidate_recordset(['review_status', 'review_message'])
        self.assertEqual(review.review_status, 'blocked')
        self.assertEqual(review.evidence_snapshot, snapshot)
        self.assertEqual(shipment.state, 'in_transit')
