"""Live read-only proof from native Accounting without a second advance ledger."""
from odoo import _, fields, models
from odoo.exceptions import AccessError
from odoo.addons.mg_voyage_settlement_evidence.models.settlement import good_bank_statement

FINANCE_GROUP = 'mg_port_agency.group_agency_finance'


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def action_mg_treasury_advances(self):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if not self.env.user.has_group(FINANCE_GROUP):
            raise AccessError(_('Agency finance access is required.'))
        self.env['mg.port.agent.advance'].check_access('read')
        return {
            'type': 'ir.actions.act_window', 'name': _('Agent advances and bank evidence'),
            'res_model': 'mg.port.agent.advance',
            'views': [(self.env.ref('mg_voyage_advance_treasury.advance_treasury_list').id, 'list'),
                      (self.env.ref('mg_voyage_advance_treasury.advance_treasury_form').id, 'form')],
            'view_mode': 'list,form',
            'domain': [('company_id', '=', self.company_id.id), ('pda_id.port_call_id.voyage_id', '=', self.id)],
            'context': {'create': False, 'edit': False, 'delete': False},
        }


class AgentAdvance(models.Model):
    _inherit = 'mg.port.agent.advance'

    mg_bank_evidence_state = fields.Selection([
        ('unverified', 'Bank debit not established'), ('matched', 'Bank debit matched'),
        ('review', 'Source review required'),
    ], string='Bank debit evidence', compute='_compute_mg_treasury', compute_sudo=False, groups=FINANCE_GROUP)
    mg_application_state = fields.Selection([
        ('unused', 'Unapplied'), ('partial', 'Partially applied'), ('complete', 'Fully applied'),
        ('review', 'Source review required'),
    ], string='Application to agent bills', compute='_compute_mg_treasury', compute_sudo=False, groups=FINANCE_GROUP)
    mg_applied_amount = fields.Monetary(string='Applied to approved agent bills', compute='_compute_mg_treasury',
                                       compute_sudo=False, groups=FINANCE_GROUP)
    mg_unapplied_amount = fields.Monetary(string='Unapplied advance amount', compute='_compute_mg_treasury',
                                         compute_sudo=False, groups=FINANCE_GROUP)
    mg_statement_ids = fields.Many2many('account.bank.statement.line', string='Original bank transaction lines',
                                        compute='_compute_mg_treasury', compute_sudo=False, groups=FINANCE_GROUP)
    mg_applied_bill_ids = fields.Many2many('account.move', string='Original bills matched to the advance',
                                           compute='_compute_mg_treasury', compute_sudo=False, groups=FINANCE_GROUP)

    def _mg_original_payment(self):
        self.ensure_one()
        self.check_access('read')
        pda = self.pda_id
        pda.check_access('read')
        pda.port_call_id.voyage_id.check_access('read')
        payment = self.payment_id
        payment.check_access('read')
        move = payment.move_id
        move.check_access('read')
        snap = self.snapshot or {}
        if (not move or move.state != 'posted' or payment.state not in ('in_process', 'paid')
                or payment.company_id != self.company_id or payment.currency_id != pda.currency_id
                or payment.partner_id.commercial_partner_id != pda.partner_id.commercial_partner_id
                or payment.payment_type != 'outbound' or payment.partner_type != 'supplier'
                or snap.get('id') != payment.id or snap.get('currency_id') != payment.currency_id.id
                or snap.get('partner_id') != payment.partner_id.id
                or self.currency_id.compare_amounts(snap.get('amount', 0), payment.amount)
                or self.currency_id.compare_amounts(payment.amount, 0) <= 0
                or move.reversal_move_ids.filtered(lambda row: row.state == 'posted')):
            return False
        return payment

    def _mg_bank_sources(self, payment, liquidity):
        sources = self.env['account.bank.statement.line']
        for line in liquidity:
            edges = line.matched_debit_ids
            if (line.balance >= 0 or line.currency_id != payment.currency_id or not line.reconciled
                    or not edges or line.matched_credit_ids):
                return self.env['account.bank.statement.line']
            counterpart = edges.debit_move_id
            statements = counterpart.move_id.statement_line_id
            if (not statements or any(not other.move_id.statement_line_id for other in counterpart)
                    or any(not good_bank_statement(statement, self.company_id, -1)
                           or statement.journal_id != payment.journal_id
                           or statement.partner_id.commercial_partner_id != payment.partner_id.commercial_partner_id
                           for statement in statements)):
                return self.env['account.bank.statement.line']
            sources |= statements
        return sources

    def _mg_bills_for_application(self, payment, counterpart):
        # Count only original payable partial reconciliations on this advance.
        # Never subtract a payment reference from the PDA estimate or gross claim.
        if any(line.account_id.account_type != 'liability_payable' or line.balance <= 0
               or line.currency_id != payment.currency_id or line.matched_debit_ids for line in counterpart):
            return False, 0, self.env['account.move']
        edges = counterpart.matched_credit_ids
        if not edges:
            return True, 0, self.env['account.move']
        bills = edges.credit_move_id.move_id
        bills.check_access('read')
        refs = self.env['mg.port.invoice.reference'].search([
            ('invoice_id', 'in', bills.ids), ('fda_id.pda_id', '=', self.pda_id.id),
            ('company_id', '=', self.company_id.id), ('fda_id.state', 'in', ('approved','financial_review','closed')),
        ])
        if (refs.invoice_id != bills or any(bill.state != 'posted' or bill.move_type != 'in_invoice'
                or bill.currency_id != payment.currency_id or bill.company_id != self.company_id
                or bill.partner_id.commercial_partner_id != payment.partner_id.commercial_partner_id
                or bill.reversal_move_ids.filtered(lambda move: move.state == 'posted') for bill in bills)
                or any(not ref.fda_id.sealed for ref in refs)):
            return False, 0, self.env['account.move']
        amount = payment.currency_id.round(sum(edges.mapped('debit_amount_currency')))
        if payment.currency_id.compare_amounts(amount, payment.amount) > 0:
            return False, 0, self.env['account.move']
        return True, amount, bills

    def _compute_mg_treasury(self):
        for ref in self:
            ref.mg_bank_evidence_state = 'review'
            ref.mg_application_state = 'review'
            ref.mg_applied_amount = 0.0
            ref.mg_unapplied_amount = 0.0
            ref.mg_statement_ids = False
            ref.mg_applied_bill_ids = False
            try:
                payment = ref._mg_original_payment()
                if not payment:
                    continue
                liquidity, counterpart, writeoff = payment._seek_for_lines()
                if not liquidity or not counterpart or writeoff:
                    continue
                bank = ref._mg_bank_sources(payment, liquidity)
                ok, amount, bills = ref._mg_bills_for_application(payment, counterpart)
            except AccessError:
                continue
            ref.mg_statement_ids = bank
            ref.mg_bank_evidence_state = 'matched' if bank else 'unverified'
            if ok:
                ref.mg_applied_bill_ids = bills
                ref.mg_applied_amount = amount
                ref.mg_unapplied_amount = ref.currency_id.round(payment.amount - amount)
                ref.mg_application_state = ('unused' if ref.currency_id.is_zero(amount)
                    else 'complete' if ref.currency_id.is_zero(ref.mg_unapplied_amount) else 'partial')
