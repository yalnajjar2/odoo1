from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_round

from .delivery import REVIEWER


class MaritimeDeliveryAttribution(models.Model):
    _name = 'mg.maritime.delivery.attribution'
    _description = 'Contractual Voyage Attribution of Final Customer Receipt'
    _check_company_auto = True

    quota_id = fields.Many2one('mg.maritime.delivery.quota', required=True, check_company=True, ondelete='restrict', index=True)
    receipt_id = fields.Many2one('mg.maritime.delivery.receipt', required=True, check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='quota_id.company_id', store=True, index=True)
    voyage_id = fields.Many2one(related='quota_id.voyage_id', store=True, index=True)
    quantity = fields.Float(required=True, digits='Product Unit')
    state = fields.Selection([('draft', 'Draft'), ('approved', 'Approved'), ('void', 'Void')],
                             default='draft', required=True, copy=False, index=True)
    reviewer_id = fields.Many2one('res.users', readonly=True, ondelete='restrict', copy=False)
    approved_at = fields.Datetime(readonly=True, copy=False)
    snapshot = fields.Json(readonly=True, copy=False)
    void_reason = fields.Char(readonly=True, copy=False)
    void_user_id = fields.Many2one('res.users', readonly=True, ondelete='restrict', copy=False)
    void_at = fields.Datetime(readonly=True, copy=False)

    def _check_sources(self):
        self.ensure_one()
        quota, receipt = self.quota_id, self.receipt_id
        quota.check_access('read')
        receipt.check_access('read')
        quota._check_quota_source()
        if (receipt.shipment_id != quota.shipment_id or receipt.company_id != quota.company_id
                or receipt.line_id != quota.line_id or receipt.uom_id != quota.uom_id):
            raise ValidationError(_('Receipt and contractual quota must share the shipment, company, line and unit.'))
        if quota.state != 'approved' or receipt.state != 'confirmed':
            raise ValidationError(_('Select an approved quota and an independently confirmed final customer receipt.'))
        receipt._validate_source(receipt.shipment_id._mg_receipt_final_leg(), allow_delivered=True)
        if receipt.document_id.attachment_id.checksum != receipt.evidence_checksum:
            raise ValidationError(_('The signed receipt file no longer matches the confirmed receipt.'))
        rounding = quota.uom_id.rounding
        if (quota.approved_cargo_id != quota.cargo_id or rounding != quota.approved_rounding
                or quota.uom_id.compare(quota.approved_line_quantity, quota.line_id.quantity) != 0):
            raise ValidationError(_('The approved quota source or unit basis has changed.'))
        if (not isfinite(self.quantity) or quota.uom_id.compare(self.quantity, 0) <= 0
                or abs(self.quantity - float_round(self.quantity, precision_rounding=rounding)) > 1e-9):
            raise ValidationError(_('Specify a positive attribution quantity rounded in the quota unit.'))

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {'quota_id', 'receipt_id', 'quantity'}
        if any(set(vals) - allowed for vals in vals_list):
            raise AccessError(_('Only draft receipt attribution inputs may be supplied.'))
        rows = super().create([dict(vals, state='draft', reviewer_id=False, approved_at=False,
                                    snapshot=False, void_reason=False, void_user_id=False, void_at=False)
                               for vals in vals_list])
        for row in rows:
            row._check_sources()
        return rows

    def write(self, vals):
        raise AccessError(_('Receipt attributions are immutable.'))

    def unlink(self):
        raise AccessError(_('Receipt attribution history cannot be deleted.'))

    def _lock_review(self):
        self.ensure_one()
        self.check_access('write')
        quota = self.quota_id
        quota.check_access('read')
        self.receipt_id.check_access('read')
        if not self.env.user.has_group(REVIEWER) or self.env.user == self.create_uid:
            raise AccessError(_('A different authorized reviewer must review the attribution.'))
        # Match the allocation and quota lock order. Both quotas for split
        # voyages and overlapping receipt attribution share the shipment row.
        quota.voyage_id.check_access('read')
        quota.voyage_id.lock_for_update()
        quota.shipment_id._lock_operations()
        self.invalidate_recordset(['state', 'reviewer_id'])

    def action_approve(self):
        self._lock_review()
        if self.state == 'approved':
            return True
        if self.state != 'draft':
            raise UserError(_('Only a draft attribution can be approved.'))
        quota, receipt = self.quota_id, self.receipt_id
        if self.env.user in (quota.reviewer_id | receipt.reviewer_id):
            raise AccessError(_('The attribution reviewer must differ from the quota and receipt reviewers.'))
        self._check_sources()
        # Bounded integrity-only aggregate includes other vessels; no hidden
        # quantities or names are returned to the caller.
        rows = self.sudo().search([('company_id', '=', self.company_id.id), ('state', '=', 'approved'),
                                   '|', ('quota_id', '=', quota.id), ('receipt_id', '=', receipt.id)])
        if rows.filtered(lambda row: row.quota_id == quota and row.receipt_id == receipt):
            raise ValidationError(_('This receipt already has an active attribution to that quota.'))
        for field, source, limit in (('quota_id', quota, quota.quantity),
                                     ('receipt_id', receipt, receipt.quantity)):
            total = sum(rows.filtered(lambda row: row[field] == source).mapped('quantity'))
            if quota.uom_id.compare(total + self.quantity, limit) > 0:
                raise ValidationError(_('Attribution exceeds the approved quota or confirmed receipt quantity.'))
        snapshot = {
            'quota_id': quota.id, 'receipt_id': receipt.id, 'cargo_id': quota.cargo_id.id,
            'voyage_id': quota.voyage_id.id, 'shipment_id': quota.shipment_id.id,
            'line_id': quota.line_id.id, 'company_id': quota.company_id.id, 'uom_id': quota.uom_id.id,
            'rounding': quota.approved_rounding, 'line_quantity': quota.approved_line_quantity,
            'quota_quantity': quota.quantity, 'receipt_quantity': receipt.quantity, 'quantity': self.quantity,
            'contract_reference': quota.contract_reference, 'responsibility_clause': quota.responsibility_clause,
            'quota_reviewer_id': quota.reviewer_id.id, 'receipt_reviewer_id': receipt.reviewer_id.id,
            'receipt_leg_id': receipt.leg_id.id, 'receipt_document_id': receipt.document_id.id,
            'receipt_file_checksum': receipt.evidence_checksum,
        }
        quota.shipment_id._touch_operation_revision()
        return super().write({'state': 'approved', 'reviewer_id': self.env.uid,
                               'approved_at': fields.Datetime.now(), 'snapshot': snapshot})

    def action_void(self, reason):
        self._lock_review()
        if self.state != 'approved' or self.reviewer_id == self.env.user:
            raise UserError(_('A different reviewer may void only an approved attribution.'))
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError(_('Record a reason for voiding the attribution.'))
        self.quota_id.shipment_id._touch_operation_revision()
        return super().write({'state': 'void', 'void_user_id': self.env.uid,
                               'void_at': fields.Datetime.now(), 'void_reason': reason.strip()})
