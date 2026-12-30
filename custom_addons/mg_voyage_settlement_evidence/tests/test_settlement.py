from datetime import timedelta
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.addons.mg_general_cargo.tests.common import CargoFixture
from odoo.addons.mg_port_agency.tests.test_agency import TestAgency
from odoo.addons.mg_maritime_delivery_evidence.tests.test_delivery import TestMaritimeCustomerReceipt

MODULE = 'mg_voyage_settlement_evidence'


@tagged('post_install', '-at_install')
class TestVoyageSettlement(CargoFixture, TransactionCase):
    _agency_approve = TestAgency._agency_approve
    _bill_reference = TestAgency._bill_reference
    _doc = TestMaritimeCustomerReceipt._doc
    _receipt = TestMaritimeCustomerReceipt._receipt

    def setUp(self):
        super().setUp()
        groups = self.env.ref(MODULE + '.group_voyage_settlement') | self.env.ref('mg_port_agency.group_agency_manager')
        for user in (self.maker, self.approver, self.manager):
            user.write({'group_ids': [Command.link(g.id) for g in groups]})
        self.approver.group_ids += self.env.ref('mg_maritime_delivery_evidence.group_delivery_reviewer')
        env = self.env['account.account'].with_company(self.company)
        def account(code, kind, reconcile=False):
            return env.create({'name': 'Synthetic ' + code, 'code': code, 'account_type': kind,
                               'reconcile': reconcile, 'company_ids': [Command.set(self.company.ids)]})
        self.expense = account('MSFEXP', 'expense')
        self.revenue = account('MSFREV', 'income')
        self.receivable = account('MSFREC', 'asset_receivable', True)
        self.payable = account('MSFPAY', 'liability_payable', True)
        self.bank = account('MSFBANK', 'asset_cash')
        self.clearing = account('MSFSUSP', 'asset_current', True)
        self.agent = self.env['res.partner'].create({'name': 'Synthetic voyage agent', 'company_id': self.company.id})
        for partner in (self.customer, self.agent):
            partner.with_company(self.company).write({
                'property_account_receivable_id': self.receivable.id,
                'property_account_payable_id': self.payable.id,
            })
        journal = self.env['account.journal'].with_company(self.company)
        self.sales = journal.create({'name': 'Synthetic freight sales', 'type': 'sale',
                                     'code': 'MFS', 'default_account_id': self.revenue.id})
        self.purchase = journal.create({'name': 'Synthetic port costs', 'type': 'purchase',
                                        'code': 'MFP', 'default_account_id': self.expense.id})
        self.bank_journal = journal.create({'name': 'Synthetic bank', 'type': 'bank', 'code': 'MBNK',
                                            'default_account_id': self.bank.id,
                                            'suspense_account_id': self.clearing.id})
        plan = self.env['account.analytic.plan'].create({'name': 'Synthetic maritime plan'})
        self.analytic = self.env['account.analytic.account'].create({
            'name': 'Synthetic voyage only', 'plan_id': plan.id, 'company_id': self.company.id,
        })
        self.clearing_pay = account('MSFOUT', 'asset_current', True)

    def _bill(self, outgoing=False, posted=True, allocation=100, amount=None):
        doc = self.env['account.move'].with_company(self.company).create({
            'move_type': 'out_invoice' if outgoing else 'in_invoice',
            'partner_id': (self.customer if outgoing else self.agent).id,
            'invoice_date': fields.Date.today(),
            'journal_id': (self.sales if outgoing else self.purchase).id,
            'invoice_line_ids': [Command.create({
                'name': 'Synthetic voyage service',
                'account_id': (self.revenue if outgoing else self.expense).id,
                'quantity': 1, 'price_unit': amount or (1250 if outgoing else 100),
                'analytic_distribution': {str(self.analytic.id): allocation},
            })],
        })
        if posted:
            doc.action_post()
        return doc

    def _link(self, voyage, invoice, category, reference=None):
        return self._as(self.env['mg.voyage.settlement.document'], self.manager).create({
            'voyage_id': voyage.id, 'invoice_id': invoice.id, 'category': category,
            'port_reference_id': reference.id if reference else False,
        })

    def _state(self, link):
        link.invalidate_recordset(['state', 'statement_line_ids'])
        return link.state

    def _bank_match(self, invoice, amount):
        statement = self.env['account.bank.statement.line'].with_company(self.company).create({
            'payment_ref': 'Synthetic original bank line ' + invoice.name,
            'journal_id': self.bank_journal.id,
            'partner_id': invoice.partner_id.id, 'amount': amount,
        })
        _, suspense, _ = statement._seek_for_lines()
        terms = invoice.line_ids.filtered(lambda line: line.account_id.account_type in ('asset_receivable', 'liability_payable'))
        suspense.account_id = terms.account_id
        (suspense + terms).reconcile()
        self.assertTrue(statement.is_reconciled)
        return statement

    def _complete_same_voyage(self, split=False):
        shipment = self._cargo_shipment()
        self._as(shipment, self.approver).write({'mg_customer_receipt_required': True})
        leg = self._as(self.env['mg.shipment.leg']).create({
            'shipment_id': shipment.id, 'origin_id': self.origin.id,
            'destination_id': self.destination.id, 'name': 'Synthetic final sea leg', 'mode': 'sea',
        })
        shipment.action_plan()
        if split:
            v = self._voyage(with_cargo=False, analytic_account_id=self.analytic.id)
            other = self._voyage(with_cargo=False, vessel_id=self.vessel_b.id)
            self._allocation(v, shipment=shipment, weight_tonnes=60, volume_m3=72, planned_package_count=12)
            self._allocation(other, shipment=shipment, weight_tonnes=40, volume_m3=48, planned_package_count=8)
            other.action_plan()
        else:
            v = self._cargo_voyage(shipment=shipment, analytic_account_id=self.analytic.id)
        tonnes, units = (60, 12) if split else (100, 20)
        load = self._port_call(v, sequence=10, agent_id=self.agent.id)
        unload = self._port_call(v, sequence=20, port_id=self.destination.id,
                                 planned_start=v.planned_end - timedelta(hours=2),
                                 planned_end=v.planned_end - timedelta(hours=1))
        for model in ('mg.port.agency.appointment', 'mg.port.pda', 'mg.port.fda'):
            self.env['mg.approval.policy'].create({
                'name': 'Synthetic explicit authority ' + model,
                'company_id': self.company.id, 'model_id': self.env['ir.model']._get_id(model),
                'minimum_amount': 0, 'approver_ids': [Command.set(self.approver.ids)], 'quorum': 1})
        appointment = self._as(self.env['mg.port.agency.appointment']).create({
            'port_call_id': load.id, 'partner_id': self.agent.id,
            'contract_reference': 'Synthetic same-voyage port appointment', 'effective_from': fields.Date.today(),
        })
        self._agency_approve(appointment)
        self._as(appointment, self.manager).action_activate()
        vals = {'contract_reference': 'Synthetic port fee', 'line_ids': [Command.create({
            'description': 'Native port service', 'quantity': 1, 'unit_price': 100,
        })]}
        pda = self._agency_approve(self._as(self.env['mg.port.pda']).create(dict(vals, appointment_id=appointment.id)))
        fda = self._agency_approve(self._as(self.env['mg.port.fda']).create(dict(vals, pda_id=pda.id)))
        self._start(v)
        shipment.action_start()
        leg.actual_start = v.actual_start
        load.action_arrive()
        self._tally(v.cargo_ids, port_call_id=load.id, weight_tonnes=tonnes, package_count=units).action_file()
        load.action_depart()
        v.leg_ids.action_start()
        v.leg_ids.action_complete()
        unload.action_arrive()
        self._tally(v.cargo_ids, port_call_id=unload.id, event_type='discharging', weight_tonnes=tonnes, package_count=units).action_file()
        unload.action_depart()
        v.action_complete()
        leg.actual_end = v.actual_end
        receipt = self._receipt(shipment, leg, self._doc(shipment, 'SIGNED-FINAL-01'), units,
                                received_at=fields.Datetime.now())
        self._as(receipt, self.approver).action_confirm()
        if split:
            self.assertEqual(shipment.state, 'in_transit')
        else:
            shipment.action_deliver()
            self.assertEqual(shipment.state, 'delivered')
        self.assertEqual(v.cargo_ids.shipment_id, shipment)
        return v, fda

    def test_same_voyage_delivery_and_two_installment_collection_and_port_payment(self):
        voyage, fda = self._complete_same_voyage()
        customer_invoice = self._bill(outgoing=True)
        port_bill = self._bill()
        port_reference = self._bill_reference(fda, port_bill)
        fuel_bill = self._bill(amount=40)
        crew_bill = self._bill(amount=60)
        count = self.env['account.move'].search_count([('company_id', '=', self.company.id)])
        sales = self._link(voyage, customer_invoice, 'freight')
        port = self._link(voyage, port_bill, 'port', port_reference)
        fuel = self._link(voyage, fuel_bill, 'fuel')
        crew = self._link(voyage, crew_bill, 'crew')
        self.assertEqual(count, self.env['account.move'].search_count([('company_id', '=', self.company.id)]))
        self.assertEqual((self._state(sales), self._state(port)), ('open', 'open'))
        first = self._bank_match(customer_invoice, 750)
        self.assertEqual(self._state(sales), 'open')
        self.assertEqual(customer_invoice.amount_residual, 500)
        second = self._bank_match(customer_invoice, 500)
        payment = self._bank_match(port_bill, -100)
        fuel_cash = self._bank_match(fuel_bill, -40)
        crew_cash = self._bank_match(crew_bill, -60)
        self.assertEqual((self._state(sales), self._state(port)), ('unverified', 'unverified'))
        bank_statement = self.env['account.bank.statement'].with_company(self.company).create({
            'name': 'Synthetic checked bank statement', 'balance_start': 0, 'balance_end_real': 1050,
            'line_ids': [Command.set((first | second | payment | fuel_cash | crew_cash).ids)],
        })
        self.assertTrue(bank_statement.is_complete and bank_statement.is_valid)
        self.assertEqual((self._state(sales), self._state(port)), ('matched', 'matched'))
        self.assertEqual(sales.statement_line_ids, first | second)
        self.assertEqual(port.statement_line_ids, payment)
        self.assertEqual(self._state(fuel), 'matched')
        self.assertEqual(self._state(crew), 'matched')
        self.assertEqual(fuel.statement_line_ids, fuel_cash)
        self.assertEqual(crew.statement_line_ids, crew_cash)
        self.assertEqual(voyage.state, 'completed')
        voyage.write({'financial_review_note': 'Synthetic bank evidence, scoped documents only',
                      'close_note': 'Administrative closure is not financial certification'})
        voyage.action_financial_review()
        self._as(voyage, self.manager).action_close()
        admin_close = voyage.close_ids.filtered(lambda item: item.kind == 'administrative_close')
        self.assertEqual(admin_close.snapshot['review_scope'], 'administrative_handover_only')
        self.assertEqual(self._state(sales), 'matched')

    def test_draft_bad_distribution_and_offset_are_not_bank_settlement(self):
        voyage = self._voyage(analytic_account_id=self.analytic.id)
        for inv in (self._bill(outgoing=True, posted=False), self._bill(outgoing=True, allocation=50)):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                self._link(voyage, inv, 'freight')
        inv = self._bill(outgoing=True)
        evidence = self._link(voyage, inv, 'freight')
        with self.assertRaises(AccessError):
            self._as(evidence, self.maker).write({'state': 'matched'})
        credit = inv._reverse_moves([{'invoice_date': fields.Date.today()}])
        credit.action_post()
        lines = (inv | credit).line_ids.filtered(lambda line: line.account_id == self.receivable)
        if not all(lines.mapped("reconciled")):
            lines.reconcile()
        self.assertEqual(inv.amount_residual, 0)
        self.assertEqual(self._state(evidence), 'source')
        self.assertFalse(evidence.statement_line_ids)

    def test_zero_residual_from_general_journal_is_not_bank_evidence(self):
        voyage = self._voyage(analytic_account_id=self.analytic.id)
        invoice = self._bill(outgoing=True)
        evidence = self._link(voyage, invoice, 'freight')
        journal = self.env['account.journal'].with_company(self.company).create({
            'name': 'Synthetic adjustment', 'type': 'general', 'code': 'MGJ',
        })
        entry = self.env['account.move'].with_company(self.company).create({
            'journal_id': journal.id, 'line_ids': [
                Command.create({'account_id': self.receivable.id, 'credit': 1250, 'partner_id': self.customer.id}),
                Command.create({'account_id': self.expense.id, 'debit': 1250, 'partner_id': self.customer.id}),
            ],
        })
        entry.action_post()
        (entry | invoice).line_ids.filtered(lambda line: line.account_id == self.receivable).reconcile()
        self.assertEqual(invoice.amount_residual, 0)
        self.assertEqual(self._state(evidence), 'unverified')
        self.assertFalse(evidence.statement_line_ids)


    def test_native_payment_registration_alone_is_not_enough(self):
        voyage = self._voyage(analytic_account_id=self.analytic.id)
        invoice = self._bill(outgoing=True, amount=100)
        evidence = self._link(voyage, invoice, 'freight')
        method = self.bank_journal.inbound_payment_method_line_ids[:1]
        self.assertTrue(method)
        method.payment_account_id = self.clearing_pay
        payment = self.env['account.payment.register'].with_company(self.company).with_context(
            active_model='account.move', active_ids=invoice.ids,
        ).create({'journal_id': self.bank_journal.id, 'payment_method_line_id': method.id})._create_payments()
        self.assertTrue(invoice.currency_id.is_zero(invoice.amount_residual))
        self.assertEqual(self._state(evidence), 'unverified')
        transaction = self.env['account.bank.statement.line'].with_company(self.company).create({
            'payment_ref': 'Synthetic collected by bank', 'journal_id': self.bank_journal.id,
            'partner_id': self.customer.id, 'amount': 100,
        })
        _, suspense, _ = transaction._seek_for_lines()
        liquidity, _, _ = payment._seek_for_lines()
        suspense.account_id = liquidity.account_id
        (liquidity | suspense).reconcile()
        self.env['account.bank.statement'].with_company(self.company).create({
            'name': 'Synthetic bank statement', 'balance_start': 0, 'balance_end_real': 100,
            'line_ids': [Command.set(transaction.ids)],
        })
        self.assertEqual(self._state(evidence), 'matched')
        self.assertEqual(evidence.statement_line_ids, transaction)

    def test_restricted_reviewer_cannot_see_another_vessel(self):
        voyage = self._voyage(analytic_account_id=self.analytic.id, vessel_id=self.vessel_b.id)
        record = self._link(voyage, self._bill(outgoing=True), 'freight')
        self.scoped.group_ids += self.env.ref(MODULE + '.group_voyage_settlement')
        self.assertFalse(self._as(record, self.scoped).search([('id', '=', record.id)]))
        with self.assertRaises(AccessError):
            self._as(voyage, self.scoped).action_mg_settlement_documents()

    def test_arabic_and_english_review_views(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_' + MODULE)._update_translations(filter_lang='ar_001')
        model = self._as(self.env['mg.voyage.settlement.document'], self.manager)
        view = self.env.ref(MODULE + '.settlement_form')
        self.assertIn('أدلة التسوية المالية للرحلة', model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Voyage settlement evidence', model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])
        self.assertIn('فاتورة المورد الأصلية المرحّلة',
                      model.with_context(lang='ar_001').get_view(view.id, 'form')['arch'])
        self.assertIn('Original posted vendor bill',
                      model.with_context(lang='en_US').get_view(view.id, 'form')['arch'])

    def test_cost_drilldown_uses_current_posted_bills_only(self):
        voyage = self._voyage(analytic_account_id=self.analytic.id)
        bill = self._bill()
        fuel = self._link(voyage, bill, 'fuel')
        crew = self._link(voyage, self._bill(), 'crew')
        other = self._link(voyage, self._bill(), 'other')

        action = self._as(voyage, self.manager).action_mg_cost_evidence()
        self.assertEqual(set(self._as(fuel, self.manager).search(action['domain']).ids),
                         set((fuel | crew).ids))
        self.assertEqual(fuel.action_open_original_cost_bill()['res_id'], bill.id)
        self.assertEqual(crew.action_open_original_cost_bill()['res_id'], crew.invoice_id.id)
        with self.assertRaises(UserError):
            other.action_open_original_cost_bill()

        self.maker.group_ids -= self.env.ref(MODULE + '.group_voyage_settlement')
        with self.assertRaises(AccessError):
            self._as(fuel, self.maker).action_open_original_cost_bill()
        disallowed = self._voyage(vessel_id=self.vessel_b.id, analytic_account_id=self.analytic.id)
        hidden = self._link(disallowed, self._bill(), 'fuel')
        self.scoped.group_ids += self.env.ref(MODULE + '.group_voyage_settlement')
        with self.assertRaises(AccessError):
            self._as(hidden, self.scoped).action_open_original_cost_bill()

        reversal = bill._reverse_moves([{'invoice_date': fields.Date.today()}])
        reversal.action_post()
        self.assertEqual(self._state(fuel), 'source')
        with self.assertRaises(UserError):
            fuel.action_open_original_cost_bill()
        self.assertEqual(crew.action_open_original_cost_bill()['res_id'], crew.invoice_id.id)

    def _shared_bill_fixture(self):
        voyage = self._voyage(analytic_account_id=self.analytic.id)
        other_analytic = self.env['account.analytic.account'].create({
            'name': 'Synthetic second voyage',
            'plan_id': self.analytic.plan_id.id, 'company_id': self.company.id,
        })
        other = self._voyage(vessel_id=self.vessel_b.id, analytic_account_id=other_analytic.id)
        self.manager.group_ids += self.env.ref('analytic.group_analytic_accounting')
        bill = self._bill(posted=False)
        line = bill.invoice_line_ids
        line.analytic_distribution = {str(self.analytic.id): 60, str(other_analytic.id): 40}
        return voyage, other, bill, line

    def test_shared_bill_observation_reads_native_line_without_financial_change(self):
        voyage, other, bill, line = self._shared_bill_fixture()
        plan_id = self.analytic.root_plan_id.id
        with self.assertRaises(UserError):
            self._as(voyage, self.manager).observe_shared_bill_line(line.id, plan_id)
        bill.action_post()
        before = (bill.write_date, line.write_date, bill.amount_residual,
                  self.env['mg.voyage.settlement.document'].search_count([]))
        first = self._as(voyage, self.manager).observe_shared_bill_line(line.id, plan_id)
        second = self._as(other, self.manager).observe_shared_bill_line(line.id, plan_id)
        self.assertEqual((float(first['observed_percentage']), float(second['observed_percentage'])),
                         (60, 40))
        self.assertEqual(first['signed_original_company_balance'], line.balance)
        self.assertEqual(first['signed_original_line_currency_amount'], line.amount_currency)
        self.assertEqual(before, (bill.write_date, line.write_date, bill.amount_residual,
                         self.env['mg.voyage.settlement.document'].search_count([])))
        with self.assertRaises(ValidationError):
            with self.cr.savepoint():
                self._link(voyage, bill, 'other')
        reversal = bill._reverse_moves([{'invoice_date': fields.Date.today()}])
        reversal.action_post()
        with self.assertRaises(UserError):
            self._as(voyage, self.manager).observe_shared_bill_line(line.id, plan_id)

    def test_shared_bill_observation_rejects_hidden_or_duplicate_voyage(self):
        voyage, _, bill, line = self._shared_bill_fixture()
        bill.action_post()
        plan_id = self.analytic.root_plan_id.id
        self.scoped.group_ids += (self.env.ref(MODULE + '.group_voyage_settlement')
                                  | self.env.ref('analytic.group_analytic_accounting')
                                  | self.env.ref('account.group_account_readonly'))
        with self.assertRaises(UserError):
            self._as(voyage, self.scoped).observe_shared_bill_line(line.id, plan_id)
        self._voyage(analytic_account_id=self.analytic.id)
        with self.assertRaises(UserError):
            self._as(voyage, self.manager).observe_shared_bill_line(line.id, plan_id)

    def test_shared_bill_observation_keeps_foreign_and_company_amounts_separate(self):
        voyage, _, bill, line = self._shared_bill_fixture()
        local = self.company.currency_id
        foreign = self.env.ref('base.EUR') if local != self.env.ref('base.EUR') else self.env.ref('base.USD')
        foreign.active = True
        bill.currency_id = foreign
        # The native rate is quoted in document units per company-currency unit.
        bill.invoice_currency_rate = 2.0
        bill.action_post()
        self.assertEqual(bill.invoice_currency_rate, 2.0)
        self.assertEqual((line.amount_currency, line.balance), (100.0, 50.0))
        result = self._as(voyage, self.manager).observe_shared_bill_line(
            line.id, self.analytic.root_plan_id.id)
        self.assertEqual(result['line_currency_id'], foreign.id)
        self.assertEqual(result['company_currency_id'], local.id)
        self.assertEqual(result['signed_original_line_currency_amount'], 100.0)
        self.assertEqual(result['signed_original_company_balance'], 50.0)
        self.assertEqual(float(result['observed_percentage']), 60.0)

    def test_contractual_bill_direct_and_independent_review(self):
        voyage, _, bill, line = self._shared_bill_fixture()
        line.analytic_distribution = {str(self.analytic.id): 100}
        bill.action_post()
        plan = self.analytic.root_plan_id.id
        maker = self._as(voyage, self.manager)
        with self.assertRaises(UserError):
            maker.request_contractual_bill_evidence(line.id, plan, '', 'Acceptance-1')
        snapshot = (bill.write_date, line.write_date, bill.amount_residual)
        self.assertTrue(maker.request_contractual_bill_evidence(line.id, plan, 'Contract-1', 'Acceptance-1'))
        with self.assertRaises(AccessError):
            maker.review_contractual_bill_evidence(line.id, True)
        self.maker.group_ids |= self.manager.group_ids
        reviewer = self._as(voyage, self.maker)
        proof = reviewer.inspect_contractual_bill_evidence(line.id, plan)
        self.assertEqual(proof['acceptance_reference'], 'Acceptance-1')
        reviewed = reviewer.review_contractual_bill_evidence(line.id, True)
        self.assertEqual(reviewed['reviewed_by_id'], self.maker.id)
        self.assertEqual(float(reviewed['invoice_amounts'][str(voyage.id)]), line.amount_currency)
        self.assertEqual(snapshot, (bill.write_date, line.write_date, bill.amount_residual))

    def test_contractual_bill_shared_rounding_and_reversal(self):
        voyage, other, bill, line = self._shared_bill_fixture()
        line.price_unit = 100.01
        line.analytic_distribution = {key: 50 for key in line.analytic_distribution}
        bill.action_post()
        plan = self.analytic.root_plan_id.id
        maker = self._as(voyage, self.manager)
        self.assertTrue(maker.request_contractual_bill_evidence(line.id, plan, 'Contract-2', 'Acceptance-2'))
        amounts = maker.inspect_contractual_bill_evidence(line.id, plan)['invoice_amounts']
        self.assertEqual(float(amounts[str(min(voyage.id, other.id))]), 50.01)
        self.assertEqual(float(amounts[str(max(voyage.id, other.id))]), 50)
        reversal = bill._reverse_moves([{'invoice_date': fields.Date.today()}])
        reversal.action_post()
        with self.assertRaises(UserError):
            maker.inspect_contractual_bill_evidence(line.id, plan)

    def test_contractual_bill_source_drift_and_audited_withdrawal(self):
        voyage, _, bill, line = self._shared_bill_fixture()
        bill.action_post()
        plan = self.analytic.root_plan_id.id
        maker = self._as(voyage, self.manager)
        maker.request_contractual_bill_evidence(line.id, plan, 'Contract-3', 'Acceptance-3')
        proof = maker.inspect_contractual_bill_evidence(line.id, plan)
        self.assertEqual(proof['kind'], 'manual_contract_service_attestation')
        self.assertEqual(proof['account_id'], line.account_id.id)
        self.assertEqual(proof['quantity'], str(line.quantity))
        line.analytic_distribution = {str(self.analytic.id): 100}
        with self.assertRaises(UserError):
            maker.inspect_contractual_bill_evidence(line.id, plan)
        self.maker.group_ids |= self.manager.group_ids
        reviewer = self._as(voyage, self.maker)
        self.assertTrue(reviewer.withdraw_contractual_bill_attestation(line.id, 'Source changed'))
        audit = self.env['mg.voyage.contractual.bill.evidence'].sudo().search([('line_id', '=', line.id)])
        self.assertEqual(audit.void_reason, 'Source changed')
        self.assertEqual(audit.voided_by_id, self.maker)
        self.assertEqual(audit.source_snapshot['distribution'], proof['distribution'])
