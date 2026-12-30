"""Experimental contractual cost evidence; not a ledger or close gate."""
from decimal import Decimal, ROUND_FLOOR

from odoo import _, fields, models
from odoo.exceptions import AccessError, UserError

from .settlement import REVIEW


def _split_minor_units(amount, increment, ratios):
    total = Decimal(str(amount)) / Decimal(str(increment))
    units = total.to_integral_value()
    if abs(total - units) > Decimal('0.00000001'):
        raise ValueError('source amount is not a whole number of currency rounding units')
    raw = {v: units * p / 100 for v, p in ratios.items()}
    assigned = {v: n.to_integral_value(rounding=ROUND_FLOOR) for v, n in raw.items()}
    ranked = sorted(raw, key=lambda v: (assigned[v] - raw[v], v))
    for voyage in ranked[:int(units - sum(assigned.values()))]:
        assigned[voyage] += 1
    return {str(v): str(n * Decimal(str(increment))) for v, n in assigned.items()}


class ContractualBillEvidence(models.Model):
    _name = 'mg.voyage.contractual.bill.evidence'
    _description = 'Experimental contractual carrier bill evidence'
    _log_access = True

    line_id = fields.Many2one('account.move.line', required=True, ondelete='restrict')
    voyage_id = fields.Many2one('mg.voyage', required=True, ondelete='restrict')
    company_id = fields.Many2one('res.company', required=True, ondelete='restrict')
    plan_id = fields.Many2one('account.analytic.plan', required=True, ondelete='restrict')
    contract_reference = fields.Char(required=True)
    acceptance_reference = fields.Char(required=True)
    requested_by_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    reviewed_by_id = fields.Many2one('res.users', ondelete='restrict')
    reviewed_at = fields.Datetime()
    source_snapshot = fields.Json(required=True)
    voided_by_id = fields.Many2one('res.users', ondelete='restrict')
    voided_at = fields.Datetime()
    void_reason = fields.Char()

    _unique_line = models.Constraint('UNIQUE(line_id)', 'Only one contractual review is allowed per original bill line.')


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def _contractual_evidence_snapshot(self, line_id, plan_id):
        data, ratios = self._contractual_bill_source(line_id, plan_id)
        line = self.env['account.move.line'].browse(line_id)
        invoice = line.move_id
        # The pilot cannot reliably associate an independently issued supplier credit.
        if self.env['account.move'].sudo().search_count([
            ('company_id', '=', self.company_id.id), ('commercial_partner_id', '=', invoice.commercial_partner_id.id),
            ('move_type', '=', 'in_refund'), ('state', '=', 'posted'),
        ], limit=1):
            raise UserError(_('A posted supplier credit requires manual review.'))
        if self.env['mg.voyage.settlement.document'].sudo().search_count([
            ('invoice_id', '=', invoice.id),
        ], limit=1):
            raise UserError(_('An existing settlement link requires manual review.'))
        try:
            return {
                'kind': 'manual_contract_service_attestation',
                'evidence_version': 1,
                'invoice_id': invoice.id,
                'bill_date': fields.Date.to_string(invoice.invoice_date),
                'accounting_date': fields.Date.to_string(invoice.date),
                'product_id': line.product_id.id,
                'account_id': line.account_id.id,
                'uom_id': line.product_uom_id.id,
                'quantity': str(line.quantity),
                'price_unit': str(line.price_unit),
                'discount': str(line.discount),
                'tax_ids': sorted(line.tax_ids.ids),
                'distribution': dict(line.analytic_distribution),
                'company_currency_id': data['company_currency_id'],
                'invoice_currency_id': data['line_currency_id'],
                'company_balance': str(data['signed_original_company_balance']),
                'invoice_amount': str(data['signed_original_line_currency_amount']),
                'supplier_id': invoice.commercial_partner_id.id,
                'ratios': {str(v): str(p.normalize()) for v, p in ratios.items()},
                'company_amounts': _split_minor_units(
                    line.balance, line.company_currency_id.rounding, ratios),
                'invoice_amounts': _split_minor_units(
                    line.amount_currency, line.currency_id.rounding, ratios),
            }
        except ValueError:
            raise UserError(_('The source amounts require manual rounding review.')) from None

    def request_contractual_bill_evidence(self, line_id, plan_id, contract_reference, acceptance_reference):
        self.ensure_one()
        if any(not isinstance(v, str) or not 1 <= len(v.strip()) <= 160
               for v in (contract_reference, acceptance_reference)):
            raise UserError(_('Enter the documented contract and accepted service references.'))
        snapshot = self._contractual_evidence_snapshot(line_id, plan_id)
        # Users have no direct model ACL: all access is routed through the scoped voyage methods.
        self.env['mg.voyage.contractual.bill.evidence'].sudo().create({
            'line_id': line_id, 'plan_id': plan_id, 'voyage_id': self.id, 'company_id': self.company_id.id,
            'contract_reference': contract_reference.strip(), 'acceptance_reference': acceptance_reference.strip(),
            'requested_by_id': self.env.uid, 'source_snapshot': snapshot,
        })
        return True

    def review_contractual_bill_evidence(self, line_id, accept_documented_service):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if (not self.env.user.has_group(REVIEW) or self.company_id != self.env.company
                or accept_documented_service is not True or type(line_id) is not int
                or not 0 < line_id < 2**31):
            raise AccessError(_('Independent contractual evidence review is required.'))
        record = self.env['mg.voyage.contractual.bill.evidence'].sudo().search([
            ('line_id', '=', line_id), ('voyage_id', '=', self.id), ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not record or record.requested_by_id.id == self.env.uid:
            raise AccessError(_('Independent contractual evidence review is required.'))
        self.env.cr.execute(
            'SELECT id FROM mg_voyage_contractual_bill_evidence WHERE id = %s FOR UPDATE', [record.id]
        )
        record.invalidate_recordset()
        if record.voided_by_id:
            raise UserError(_('This attestation has been withdrawn and requires manual review.'))
        current = self._contractual_evidence_snapshot(line_id, record.plan_id.id)
        if current != record.source_snapshot:
            raise UserError(_('The source evidence changed and requires manual review.'))
        if not record.reviewed_by_id:
            record.write({'reviewed_by_id': self.env.uid, 'reviewed_at': fields.Datetime.now()})
        return {**current, 'contract_reference': record.contract_reference,
                'acceptance_reference': record.acceptance_reference,
                'reviewed_by_id': record.reviewed_by_id.id}

    def inspect_contractual_bill_evidence(self, line_id, plan_id):
        self.ensure_one()
        current = self._contractual_evidence_snapshot(line_id, plan_id)
        record = self.env['mg.voyage.contractual.bill.evidence'].sudo().search([
            ('line_id', '=', line_id), ('voyage_id', '=', self.id),
            ('company_id', '=', self.company_id.id), ('plan_id', '=', plan_id),
        ], limit=1)
        if not record or record.voided_by_id or current != record.source_snapshot:
            raise UserError(_('The source evidence changed and requires manual review.'))
        return {**current, 'contract_reference': record.contract_reference,
                'acceptance_reference': record.acceptance_reference,
                'requested_by_id': record.requested_by_id.id,
                'reviewed_by_id': record.reviewed_by_id.id}

    def withdraw_contractual_bill_attestation(self, line_id, reason):
        """Withdraw the review without touching source accounting or discarding the audit snapshot."""
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if (not self.env.user.has_group(REVIEW) or self.company_id != self.env.company
                or type(line_id) is not int or not 0 < line_id < 2**31
                or not isinstance(reason, str) or not 1 <= len(reason.strip()) <= 160):
            raise AccessError(_('A scoped reviewer and withdrawal reason are required.'))
        source = self.env['account.move.line'].search([
            ('id', '=', line_id), ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not source:
            raise AccessError(_('A scoped reviewer and withdrawal reason are required.'))
        source.move_id.check_access('read')
        record = self.env['mg.voyage.contractual.bill.evidence'].sudo().search([
            ('line_id', '=', line_id), ('voyage_id', '=', self.id), ('company_id', '=', self.company_id.id),
        ], limit=1)
        if not record or record.requested_by_id.id == self.env.uid:
            raise AccessError(_('A scoped independent reviewer is required.'))
        self.env.cr.execute(
            'SELECT id FROM mg_voyage_contractual_bill_evidence WHERE id = %s FOR UPDATE', [record.id]
        )
        record.invalidate_recordset()
        if not record.voided_by_id:
            record.write({'voided_by_id': self.env.uid, 'voided_at': fields.Datetime.now(),
                          'void_reason': reason.strip()})
        return True
