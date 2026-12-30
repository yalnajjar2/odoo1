from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_round

from .delivery import REVIEWER


class MaritimeDeliveryQuota(models.Model):
    _name = 'mg.maritime.delivery.quota'
    _description = 'Contractual Voyage Delivery Quota'
    _check_company_auto = True

    cargo_id = fields.Many2one('mg.voyage.cargo', required=True, check_company=True, ondelete='restrict')
    voyage_id = fields.Many2one(related='cargo_id.voyage_id', store=True, index=True)
    shipment_id = fields.Many2one('mg.shipment', required=True, check_company=True, ondelete='restrict')
    line_id = fields.Many2one('mg.shipment.line', required=True, check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='shipment_id.company_id', store=True, index=True)
    uom_id = fields.Many2one('uom.uom', required=True, ondelete='restrict')
    quantity = fields.Float(required=True, digits='Product Unit')
    contract_reference = fields.Char(required=True)
    responsibility_clause = fields.Char(required=True)
    state = fields.Selection([('draft', 'Draft'), ('approved', 'Approved')], default='draft', required=True, copy=False)
    reviewer_id = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict')
    approved_cargo_id = fields.Many2one('mg.voyage.cargo', readonly=True, copy=False, ondelete='restrict')
    approved_at = fields.Datetime(readonly=True, copy=False)
    approved_line_quantity = fields.Float(readonly=True, copy=False, digits='Product Unit')
    approved_rounding = fields.Float(readonly=True, copy=False)

    _one_quota_per_allocation = models.Constraint(
        'UNIQUE(approved_cargo_id)', 'A cargo allocation can have only one contractual delivery quota.')

    def _check_quota_source(self):
        self.ensure_one()
        for record in (self.cargo_id, self.voyage_id, self.voyage_id.vessel_id, self.shipment_id, self.line_id):
            record.check_access('read')
        if (self.cargo_id.shipment_id != self.shipment_id
                or self.cargo_id.shipment_line_id != self.line_id
                or self.line_id.shipment_id != self.shipment_id
                or self.voyage_id.company_id != self.shipment_id.company_id
                or self.line_id.uom_id != self.uom_id):
            raise ValidationError(_('The allocation, shipment line, company and native unit must match.'))
        if not self.contract_reference.strip() or not self.responsibility_clause.strip():
            raise ValidationError(_('Specify the contract and the clause assigning final delivery responsibility.'))
        rounding = self.uom_id.rounding
        if (not isfinite(self.quantity) or self.uom_id.compare(self.quantity, 0) <= 0
                or abs(self.quantity - float_round(self.quantity, precision_rounding=rounding)) > 1e-9
                or self.uom_id.compare(self.quantity, self.line_id.quantity) > 0):
            raise ValidationError(_('Enter an exact positive quantity within the shipment line in its native unit.'))

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {'cargo_id', 'shipment_id', 'line_id', 'uom_id', 'quantity',
                   'contract_reference', 'responsibility_clause'}
        if any(set(vals) - allowed for vals in vals_list):
            raise AccessError(_('Only draft delivery quota inputs may be supplied.'))
        # Explicitly set workflow fields to defeat create context defaults.
        rows = super().create([dict(vals, state='draft', reviewer_id=False, approved_at=False, approved_cargo_id=False,
                                    approved_line_quantity=0, approved_rounding=0) for vals in vals_list])
        for row in rows:
            row._check_quota_source()
        return rows

    def write(self, vals):
        raise AccessError(_('Delivery quotas are immutable.'))

    def unlink(self):
        raise AccessError(_('Delivery quotas cannot be deleted.'))

    def action_approve(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group(REVIEWER) or self.create_uid == self.env.user:
            raise AccessError(_('A different authorized reviewer must approve the delivery quota.'))
        shipment = self.shipment_id
        # Same lock order as cargo allocation writes: voyage then shipment.
        self.voyage_id.lock_for_update()
        shipment._lock_operations()
        self.invalidate_recordset(['state'])
        self.cargo_id.invalidate_recordset(['shipment_id', 'shipment_line_id'])
        self.line_id.invalidate_recordset(['quantity', 'uom_id'])
        self._check_quota_source()
        if self.state == 'approved':
            return True
        if shipment.state in ('draft', 'cancelled', 'delivered') or self.voyage_id.state in ('draft', 'cancelled'):
            raise UserError(_('Approve a quota on a planned or active shipment and voyage.'))
        # Integrity-only cross-vessel aggregation: access to this quota and all
        # its sources was checked above. Do not return hidden rows to the caller.
        totals = self.sudo().search([('company_id', '=', self.company_id.id),
                                     ('line_id', '=', self.line_id.id),
                                     ('state', '=', 'approved')])
        rounding = self.uom_id.rounding
        if any(q.uom_id != self.uom_id or q.approved_rounding != rounding
               or self.uom_id.compare(q.approved_line_quantity, self.line_id.quantity) != 0 for q in totals):
            raise ValidationError(_('Earlier quotas use a different quantity basis and require review.'))
        if self.cargo_id in totals.cargo_id:
            raise ValidationError(_('This allocation already has an approved delivery quota.'))
        if self.uom_id.compare(sum(totals.mapped('quantity')) + self.quantity, self.line_id.quantity) > 0:
            raise ValidationError(_('Approved voyage quotas cannot exceed the shipment line quantity.'))
        shipment._touch_operation_revision()
        return super().write({'state': 'approved', 'reviewer_id': self.env.uid,
                               'approved_at': fields.Datetime.now(), 'approved_cargo_id': self.cargo_id.id,
                               'approved_line_quantity': self.line_id.quantity,
                               'approved_rounding': rounding})
