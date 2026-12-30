from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError

MODULE = 'mg_voyage_financial_close'
APPROVER = MODULE + '.group_close_approver'
REVIEW = 'mg_voyage_settlement_evidence.group_voyage_settlement'
CATEGORIES = ('freight', 'port', 'fuel', 'crew', 'insurance', 'other')
SYSTEM = frozenset({'company_id', 'record_state', 'review_status', 'review_message', 'approver_id',
                    'approved_at', 'evidence_snapshot', 'document_exceptions', 'create_uid', 'create_date',
                    'write_uid', 'write_date', 'id'})


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def action_mg_financial_close_reviews(self):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if not self.env.user.has_group(REVIEW):
            raise AccessError(_('Voyage settlement access is required.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Voyage financial close reviews'),
            'res_model': 'mg.voyage.financial.close', 'view_mode': 'list,form',
            'domain': [('company_id', '=', self.company_id.id), ('voyage_id', '=', self.id)],
            'context': {'default_voyage_id': self.id},
        }


class FinancialClose(models.Model):
    _name = 'mg.voyage.financial.close'
    _description = 'Voyage Financial Close Review'
    _rec_name = 'voyage_id'
    _check_company_auto = True
    _order = 'id desc'

    voyage_id = fields.Many2one('mg.voyage', required=True, check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='voyage_id.company_id', store=True, index=True)
    policy_reference = fields.Char(string='Approved accounting policy reference', required=True)
    review_note = fields.Text(string='Sources and completeness review', required=True)
    use_contractual_delivery = fields.Boolean(string='Review this voyage’s contractual delivery only', copy=False)
    contractual_scope_reference = fields.Char(string='Split delivery authorization reference', copy=False)
    contractual_scope_until = fields.Date(string='Split delivery authorization expires on', copy=False)
    require_freight = fields.Boolean(string='Require freight revenue')
    require_port = fields.Boolean(string='Require port and agent costs')
    require_fuel = fields.Boolean(string='Require fuel costs')
    require_crew = fields.Boolean(string='Require crew costs')
    require_insurance = fields.Boolean(string='Require insurance costs')
    require_other = fields.Boolean(string='Require other voyage costs')
    record_state = fields.Selection([('draft', 'Draft'), ('approved', 'Approval recorded')],
                                    default='draft', required=True, readonly=True, copy=False)
    review_status = fields.Selection([('draft', 'Not approved'), ('current', 'Approval is current'),
                                      ('blocked', 'Reapproval required')],
                                     compute='_compute_review_status', compute_sudo=False)
    review_message = fields.Text(compute='_compute_review_status', compute_sudo=False)
    document_exceptions = fields.Text(string='Linked documents blocking approval',
                                      compute='_compute_document_exceptions', compute_sudo=False, groups=REVIEW)
    approver_id = fields.Many2one('res.users', string='Approved by', readonly=True, copy=False, ondelete='restrict')
    approved_at = fields.Datetime(string='Approved at', readonly=True, copy=False)
    evidence_snapshot = fields.Json(readonly=True, copy=False)

    def _policy_selected(self):
        self.ensure_one()
        return [category for category in CATEGORIES if self['require_' + category]]

    @api.constrains('policy_reference', 'review_note', *['require_' + category for category in CATEGORIES])
    def _check_policy(self):
        for record in self:
            if not ((record.policy_reference or '').strip() and (record.review_note or '').strip() and record._policy_selected()):
                raise ValidationError(_('Provide the approved policy reference, completeness note and at least one required cost or revenue class.'))

    @api.model_create_multi
    def create(self, vals_list):
        if any(SYSTEM & vals.keys() for vals in vals_list) or any(
                'default_' + field in self.env.context for field in SYSTEM):
            raise AccessError(_('Financial close approval and source evidence are workflow-controlled.'))
        rows = super().create(vals_list)
        for row in rows:
            row.voyage_id.check_access('read')
            row.voyage_id.vessel_id.check_access('read')
        return rows

    def write(self, vals):
        self.check_access('write')
        self.lock_for_update()
        self.invalidate_recordset(['record_state'])
        if SYSTEM & vals.keys() or 'voyage_id' in vals or any(row.record_state != 'draft' for row in self):
            raise AccessError(_('Keep the original financial close record; prepare a new review instead.'))
        return super().write(vals)

    def unlink(self):
        raise AccessError(_('Financial close history cannot be deleted.'))

    def _linked_close_documents(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group(REVIEW):
            raise AccessError(_('Voyage settlement access is required.'))
        voyage = self.voyage_id
        voyage.check_access('read')
        voyage.vessel_id.check_access('read')
        return self.env['mg.voyage.settlement.document'].search([
            ('voyage_id', '=', voyage.id), ('company_id', '=', voyage.company_id.id)], order='id')

    def _close_document_result(self, reference):
        invoice = reference.invoice_id
        if not reference._source_is_current():
            reversals = invoice.reversal_move_ids
            reversals.check_access('read')
            if reversals.filtered(lambda item: item.state == 'posted'):
                return _('A posted reversal exists.'), False
            if invoice.state != 'posted':
                return _('The original document is not posted.'), False
            return _('The original document no longer meets voyage allocation or source requirements.'), False
        if not invoice.currency_id.is_zero(invoice.amount_residual):
            return _('A linked accounting document still has an open balance.'), False
        statements = reference._statement_sources()
        if not statements:
            return _('A linked accounting document has no current bank reconciliation evidence.'), False
        return False, statements

    @api.depends('voyage_id')
    @api.depends_context('uid', 'lang', 'company', 'allowed_company_ids')
    def _compute_document_exceptions(self):
        for row in self:
            row.document_exceptions = False
            if not row.id:
                continue
            try:
                details = []
                for reference in row._linked_close_documents():
                    reason, _statements = row._close_document_result(reference)
                    if reason:
                        details.append('%s: %s' % (reference.invoice_id.display_name, reason))
            except AccessError:
                row.document_exceptions = _('Source access is incomplete for this user.')
            else:
                row.document_exceptions = '\n'.join(details) or False

    def _complete_contractual_source(self, model_name, domain):
        source = self.env[model_name]
        rows = source.search(domain, order='id')
        # Only compare counts within this voyage and legal entity. Never use
        # privileged source data or disclose restricted scope to the caller.
        if len(rows) != source.sudo().search_count(domain):
            raise AccessError(_('Source access is incomplete for this user.'))
        return rows

    def _contractual_allocations(self):
        return self._complete_contractual_source('mg.voyage.cargo', [
            ('voyage_id', '=', self.voyage_id.id), ('company_id', '=', self.company_id.id)])

    def _contractual_coverage(self):
        scope_reference = (self.contractual_scope_reference or '').strip()
        scope_until = self.contractual_scope_until
        if not scope_reference or not scope_until or scope_until < fields.Date.today():
            raise UserError(_('A current, documented authorization is required for the split delivery review.'))
        allocations = self._contractual_allocations()
        if not allocations:
            raise UserError(_('There is no voyage cargo allocation to review.'))
        quotas = self._complete_contractual_source('mg.maritime.delivery.quota', [
            ('cargo_id', 'in', allocations.ids), ('company_id', '=', self.company_id.id),
            ('state', '=', 'approved')])
        by_cargo = {q.cargo_id.id: q for q in quotas}
        if len(quotas) != len(allocations) or set(by_cargo) != set(allocations.ids):
            raise UserError(_('Every current cargo allocation requires an approved delivery quota.'))
        attributions = self._complete_contractual_source('mg.maritime.delivery.attribution', [
            ('quota_id', 'in', quotas.ids), ('company_id', '=', self.company_id.id),
            ('state', '=', 'approved')])
        coverage = []
        for cargo in allocations:
            quota = by_cargo[cargo.id]
            if (not cargo.has_filed_tally or not (cargo.loaded_weight_tonnes or cargo.loaded_package_count)
                    or quota.uom_id.compare(quota.quantity, 0) <= 0
                    or abs(cargo.onboard_weight_tonnes) > 1e-6 or cargo.onboard_package_count):
                raise UserError(_('Each cargo allocation must have actual loading and full discharge evidence.'))
            rows = attributions.filtered(lambda entry: entry.quota_id == quota)
            if not rows or quota.uom_id.compare(sum(rows.mapped('quantity')), quota.quantity) != 0:
                raise UserError(_('Confirmed customer receipts do not fully cover each approved voyage quota.'))
            for row in rows:
                row._check_sources()
                if not row.snapshot:
                    raise UserError(_('A receipt allocation has no independent approval snapshot.'))
            # Preserve the exact evidence, not just quantities. Replacement,
            # correction or void changes the approved review's live identity.
            tallies = cargo._effective_tallies(cargo)
            coverage.append({'cargo_id': cargo.id, 'quota_id': quota.id,
                             'quota_quantity': quota.quantity, 'uom_id': quota.uom_id.id,
                             'tally_ids': sorted(tallies.ids),
                             'attributions': [[row.id, row.snapshot] for row in rows]})
        return {'authorization_reference': scope_reference,
                'authorization_until': fields.Date.to_string(scope_until),
                'allocations': coverage}

    def _build_close_evidence(self):
        self.ensure_one()
        voyage = self.voyage_id
        voyage.check_access('read')
        voyage.vessel_id.check_access('read')
        event = voyage.close_ids.sorted('id')[-1:]
        if voyage.state != 'closed' or not event or event.kind != 'administrative_close':
            raise UserError(_('Complete the administrative close before financial close review.'))

        if self.use_contractual_delivery:
            coverage = self._contractual_coverage()
        else:
            allocations = self.env['mg.voyage.cargo'].search([
                ('voyage_id', '=', voyage.id), ('company_id', '=', voyage.company_id.id)])
            shipments = allocations.shipment_id.sorted('id')
            shipments.check_access('read')
            if not shipments:
                raise UserError(_('There is no delivered cargo shipment to review in this pilot.'))
            coverage = []
            Evidence = self.env['mg.maritime.delivery.receipt']
            for shipment in shipments:
                if shipment.state != 'delivered' or not shipment.mg_customer_receipt_required:
                    raise UserError(_('Each linked shipment must be delivered using independently confirmed customer receipts.'))
                receipts = Evidence.search([('shipment_id', '=', shipment.id), ('state', '=', 'confirmed')])
                totals = defaultdict(float)
                for receipt in receipts:
                    totals[receipt.line_id.id] += receipt.quantity
                if not shipment.line_ids or any(line.uom_id.compare(totals[line.id], line.quantity) != 0
                                                for line in shipment.line_ids):
                    raise UserError(_('Confirmed customer receipts do not fully cover a linked shipment.'))
                coverage.append([shipment.id, fields.Datetime.to_string(shipment.delivered_at), sorted(receipts.ids)])

        references = self._linked_close_documents()
        missing = set(self._policy_selected()) - set(references.mapped('category'))
        if missing:
            # Server-side callers may omit lang. Resolve the same locale for
            # both the message and the displayed accounting categories.
            locale = self.env.lang or self.env.user.lang or 'en_US'
            ui_env = self.with_context(lang=locale).env
            labels = dict(references._fields['category']._description_selection(ui_env))
            raise UserError(ui_env._(
                'Missing required accounting classes: %s.',
                ', '.join(labels[key] for key in sorted(missing)),
            ))
        evidence = []
        for reference in references:
            reason, statements = self._close_document_result(reference)
            if reason:
                raise UserError(reason)
            invoice = reference.invoice_id
            # A recreated reconciliation with the same amounts is a new act.
            # Capture original ORM reconciliation IDs for invoice and clearing edges.
            journal_terms = invoice.line_ids.filtered(
                lambda line: line.account_id.account_type in ('asset_receivable', 'liability_payable'))
            direct_edges = journal_terms.matched_debit_ids | journal_terms.matched_credit_ids
            neighbors = (direct_edges.debit_move_id | direct_edges.credit_move_id) - journal_terms
            payments = neighbors.move_id.origin_payment_id
            bank_edges = self.env['account.partial.reconcile']
            for payment in payments:
                clearing = payment._seek_for_lines()[0]
                bank_edges |= clearing.matched_debit_ids | clearing.matched_credit_ids
            evidence.append({
                'reference': reference.id, 'category': reference.category, 'invoice': invoice.id,
                'currency': invoice.currency_id.id, 'amount': invoice.amount_total,
                'posting_date': fields.Date.to_string(invoice.date),
                'reconciliation_ids': sorted((direct_edges | bank_edges).ids),
                'bank_transactions': [
                    [line.id, line.statement_id.id, line.amount, fields.Date.to_string(line.date)]
                    for line in statements.sorted('id')
                ],
            })

        return {'scope': ('configured_contractual_delivery_review' if self.use_contractual_delivery
                          else 'configured_document_review'), 'administrative_event_id': event.id,
                'analytic_account_id': voyage.analytic_account_id.id, 'required_categories': self._policy_selected(),
                'shipments': coverage, 'documents': evidence}

    def _compute_review_status(self):
        for row in self:
            row.review_status = 'draft'
            row.review_message = False
            if row.record_state != 'approved':
                continue
            try:
                current = row._build_close_evidence()
            except AccessError:
                row.review_status = 'blocked'
                row.review_message = _('Source access is incomplete for this user.')
            except UserError as problem:
                row.review_status = 'blocked'
                row.review_message = str(problem)
            else:
                row.review_status = 'current' if current == row.evidence_snapshot else 'blocked'
                if row.review_status == 'blocked':
                    row.review_message = _('The original evidence changed. Preserve this approval and prepare a new review.')

    def action_approve_close(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group(APPROVER) or self.create_uid == self.env.user:
            raise AccessError(_('A different authorized finance approver must review this close.'))
        self.voyage_id.check_access('read')
        self.voyage_id.lock_for_update()
        self.lock_for_update()
        self.invalidate_recordset(['record_state'])
        if self.record_state != 'draft':
            raise UserError(_('This approval is historic. Prepare a new review if evidence has changed.'))
        if self.use_contractual_delivery:
            shipments = self._contractual_allocations().shipment_id.sorted('id')
            shipments.check_access('read')
            # Attribution approval and void lock voyage then shipment. The
            # isolated finance approval must not race a shared receipt change.
            shipments.lock_for_update()
        payload = self._build_close_evidence()
        return super().write({
            'record_state': 'approved', 'approver_id': self.env.uid,
            'approved_at': fields.Datetime.now(), 'evidence_snapshot': payload,
        })
