"""Live evidence derived from native ledger; no posting or financial approval."""
from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

REVIEW = 'mg_voyage_settlement_evidence.group_voyage_settlement'
TERMS = frozenset({'asset_receivable', 'liability_payable'})


def matched_counterparts(lines):
    """Only native partial reconciliation edges, not payment status or link fields."""
    return lines.matched_debit_ids.debit_move_id | lines.matched_credit_ids.credit_move_id


def good_bank_statement(statement, company, flow):
    if not statement:
        return False
    statement.check_access('read')
    parent = statement.statement_id
    parent.check_access('read')
    return (statement.company_id == company and statement.move_id.state == 'posted'
            and statement.journal_id.type == 'bank' and statement.is_reconciled
            and parent and parent.company_id == company and parent.is_complete and parent.is_valid
            and statement.amount * flow > 0
            and not statement.move_id.reversal_move_ids.filtered(lambda move: move.state == 'posted'))


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def action_mg_settlement_documents(self):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if not self.env.user.has_group(REVIEW):
            raise AccessError(_('Voyage settlement access is required.'))
        self.env['mg.voyage.settlement.document'].check_access('read')
        return {
            'type': 'ir.actions.act_window', 'name': _('Voyage settlement evidence'),
            'res_model': 'mg.voyage.settlement.document', 'view_mode': 'list,form',
            'domain': [('company_id', '=', self.company_id.id), ('voyage_id', '=', self.id)],
            'context': {'default_voyage_id': self.id},
        }

    def action_mg_cost_evidence(self):
        action = self.action_mg_settlement_documents()
        return dict(action, name=_('Fuel and crew accounting sources'),
                    domain=action['domain'] + [('category', 'in', ['fuel', 'crew'])],
                    context={'create': False, 'edit': False, 'delete': False})


class VoyageSettlementDocument(models.Model):
    _name = 'mg.voyage.settlement.document'
    _description = 'Voyage Original Settlement Document'
    _check_company_auto = True
    _rec_name = 'invoice_id'

    voyage_id = fields.Many2one('mg.voyage', required=True, ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one(related='voyage_id.company_id', store=True, index=True)
    invoice_id = fields.Many2one('account.move', string='Original accounting document', required=True,
                                  ondelete='restrict', check_company=True, index=True)
    category = fields.Selection([
        ('freight', 'Freight revenue'), ('port', 'Port and agent cost'), ('fuel', 'Fuel cost'),
        ('crew', 'Crew cost'), ('insurance', 'Insurance cost'), ('other', 'Other voyage cost'),
    ], required=True)
    port_reference_id = fields.Many2one('mg.port.invoice.reference', string='Original port bill reference',
                                       ondelete='restrict', check_company=True)
    state = fields.Selection([
        ('source', 'Source needs review'), ('open', 'Open balance'),
        ('unverified', 'Bank evidence incomplete'), ('matched', 'Bank evidence matched'),
    ], compute='_compute_settlement', string='Settlement evidence', compute_sudo=False)
    amount_residual = fields.Monetary(related='invoice_id.amount_residual', compute_sudo=False)
    currency_id = fields.Many2one(related='invoice_id.currency_id', compute_sudo=False)
    statement_line_ids = fields.Many2many('account.bank.statement.line', string='Matched bank statement lines',
                                         compute='_compute_settlement', compute_sudo=False)

    _invoice_once = models.Constraint(
        'UNIQUE(invoice_id)', 'A whole accounting document can be linked to only one voyage.')

    def _source_is_current(self):
        self.ensure_one()
        v, invoice = self.voyage_id, self.invoice_id
        v.check_access('read')
        v.vessel_id.check_access('read')
        invoice.check_access('read')
        if (invoice.company_id != v.company_id or invoice.state != 'posted'
                or invoice.move_type != ('out_invoice' if self.category == 'freight' else 'in_invoice')
                or invoice.reversal_move_ids.filtered(lambda move: move.state == 'posted')):
            return False
        if self.category == 'port':
            ref = self.port_reference_id
            ref.check_access('read')
            if not ref or ref.fda_id.port_call_id.voyage_id != v or ref.invoice_id != invoice:
                return False
        elif self.port_reference_id:
            return False
        analytic = v.analytic_account_id
        if not analytic or analytic.company_id != v.company_id:
            return False
        invoice_lines = invoice.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
        if not invoice_lines or invoice.currency_id.compare_amounts(invoice.amount_total, 0) <= 0:
            return False
        # Each source product line must be allocated fully to this voyage.
        # Odoo composite keys may contain axes from different analytic plans.
        key = str(analytic.id)
        return all(
            abs(sum(percentage for axes, percentage in (line.analytic_distribution or {}).items()
                    if key in axes.split(',')) - 100.0) < 1e-6 for line in invoice_lines
        )

    def action_open_original_cost_bill(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group(REVIEW):
            raise AccessError(_('Voyage settlement access is required.'))
        if self.company_id not in self.env.companies:
            raise AccessError(_('This voyage is not in an enabled company.'))
        if self.category not in ('fuel', 'crew') or not self._source_is_current():
            raise UserError(_('Review the fuel or crew accounting source before opening it.'))
        return {
            'type': 'ir.actions.act_window',
            'name': _('Original posted vendor bill'),
            'res_model': 'account.move', 'res_id': self.invoice_id.id,
            'view_mode': 'form', 'views': [(False, 'form')],
            'target': 'current', 'context': {'create': False, 'edit': False, 'delete': False},
        }

    def _statement_sources(self):
        self.ensure_one()
        inv = self.invoice_id
        valid = self.env['account.bank.statement.line']
        terms = inv.line_ids.filtered(lambda line: line.account_id.account_type in TERMS)
        if not terms or not all(terms.mapped('reconciled')):
            return valid
        flow = 1 if inv.move_type == 'out_invoice' else -1
        # Require settlement from a native bank line or a non-grouped, no-write-off
        # native payment whose clearing entry is itself bank-reconciled.
        for term in terms:
            others = matched_counterparts(term)
            if not others:
                return self.env['account.bank.statement.line']
            for counterpart in others:
                move = counterpart.move_id
                if move.state != 'posted' or move.company_id != inv.company_id:
                    return self.env['account.bank.statement.line']
                statement = move.statement_line_id
                if statement:
                    if not good_bank_statement(statement, inv.company_id, flow):
                        return self.env['account.bank.statement.line']
                    valid |= statement
                    continue
                payment = move.origin_payment_id
                if not payment or move.reversal_move_ids.filtered(lambda row: row.state == 'posted'):
                    return self.env['account.bank.statement.line']
                payment.check_access('read')
                liquidity, paired, writeoff = payment._seek_for_lines()
                # Guard against grouping, invoice disbursement mixes and write-offs.
                if (writeoff or not liquidity or not paired or not all(liquidity.mapped('reconciled'))
                        or matched_counterparts(paired).move_id != inv):
                    return self.env['account.bank.statement.line']
                for line in liquidity:
                    opposite = matched_counterparts(line)
                    if not opposite or any(not good_bank_statement(
                            bank_line.move_id.statement_line_id, inv.company_id, flow)
                            for bank_line in opposite):
                        return self.env['account.bank.statement.line']
                    valid |= opposite.move_id.statement_line_id
        return valid

    @api.depends('invoice_id.state', 'invoice_id.amount_residual', 'invoice_id.payment_state',
                 'invoice_id.reversal_move_ids.state', 'invoice_id.invoice_line_ids.analytic_distribution',
                 'voyage_id.analytic_account_id', 'category', 'port_reference_id')
    def _compute_settlement(self):
        for record in self:
            record.statement_line_ids = False
            if not record._source_is_current():
                record.state = 'source'
            elif not record.currency_id.is_zero(record.amount_residual):
                record.state = 'open'
            else:
                statements = record._statement_sources()
                record.statement_line_ids = statements
                record.state = 'matched' if statements else 'unverified'

    @api.model_create_multi
    def create(self, vals_list):
        fields_owned = {'company_id', 'state', 'currency_id', 'amount_residual', 'statement_line_ids',
                        'create_uid', 'create_date', 'write_uid', 'write_date'}
        if any(fields_owned & vals.keys() for vals in vals_list) or any(
                'default_' + field in self.env.context for field in fields_owned):
            raise AccessError(_('Settlement evidence fields are derived from native accounting.'))
        rows = super().create(vals_list)
        for row in rows:
            if not row._source_is_current():
                raise ValidationError(_('Link a posted original document fully allocated to this voyage and its native port reference when required.'))
        return rows

    def write(self, vals):
        raise AccessError(_('Original accounting links are permanent in this pilot. Correct the original records.'))

    def unlink(self):
        raise AccessError(_('Original voyage accounting links cannot be deleted.'))
