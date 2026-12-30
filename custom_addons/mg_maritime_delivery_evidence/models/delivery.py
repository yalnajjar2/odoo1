"""Company-scoped final consignee receipt; no inventory or journal side effects."""
from collections import defaultdict
from math import isfinite
from unicodedata import normalize

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_round

REVIEWER = 'mg_maritime_delivery_evidence.group_delivery_reviewer'
SERVER_FIELDS = frozenset({'state', 'receipt_key', 'evidence_checksum', 'reviewer_id', 'reviewed_at', 'company_id', 'id', 'create_uid', 'create_date', 'write_uid', 'write_date', 'uom_id'})


class Shipment(models.Model):
    _inherit = 'mg.shipment'

    mg_customer_receipt_required = fields.Boolean(
        string='Require reviewed customer receipt', copy=False,
        help='Optional policy for a new maritime shipment. Existing shipments are unchanged.')

    def _mg_check_receipt_policy(self):
        if not self.env.user.has_group(REVIEWER):
            raise AccessError(_('Only a maritime delivery reviewer can change this policy.'))

    @api.model_create_multi
    def create(self, vals_list):
        # Normalize context defaults explicitly to prevent default-policy bypass.
        for vals in vals_list:
            enabled = vals.get('mg_customer_receipt_required', self.env.context.get('default_mg_customer_receipt_required', False))
            if enabled:
                self._mg_check_receipt_policy()
            vals['mg_customer_receipt_required'] = bool(enabled)
        return super().create(vals_list)

    def write(self, vals):
        if 'mg_customer_receipt_required' in vals:
            self._mg_check_receipt_policy()
            self._lock_operations()
            if any(shipment.state != 'draft' for shipment in self):
                raise UserError(_('The customer receipt policy is locked once shipment planning starts.'))
        return super().write(vals)

    def action_plan(self):
        self._lock_operations()
        for shipment in self.filtered('mg_customer_receipt_required'):
            if not shipment.maritime_cargo or not shipment.leg_ids.filtered(lambda leg: leg.mode == 'sea'):
                raise UserError(_('The receipt policy requires a maritime shipment with a sea leg.'))
            if not shipment.consignee_id:
                raise UserError(_('Set the intended consignee before planning this shipment.'))
        return super().action_plan()

    def _set_state(self, state, allowed):
        if state == 'delivered':
            self._lock_operations()
            for shipment in self.filtered('mg_customer_receipt_required'):
                receipts = self.env['mg.maritime.delivery.receipt'].search([
                    ('shipment_id', '=', shipment.id), ('state', '=', 'confirmed')])
                totals = defaultdict(float)
                final_leg = shipment._mg_receipt_final_leg()
                for receipt in receipts:
                    receipt._validate_source(final_leg)
                    totals[receipt.line_id.id] += receipt.quantity
                if not shipment.line_ids or any(
                        line.uom_id.compare(totals[line.id], line.quantity) != 0 for line in shipment.line_ids):
                    raise UserError(_('The independently confirmed customer receipts must cover every cargo line.'))
        return super()._set_state(state, allowed)

    def _mg_receipt_final_leg(self):
        self.ensure_one()
        # Transport legs retain Odoo's sequence and id ordering.
        return self.leg_ids.sorted(lambda leg: (leg.sequence, leg.id))[-1:]

    def action_mg_customer_receipts(self):
        self.ensure_one()
        self.check_access('read')
        self.env['mg.maritime.delivery.receipt'].check_access('read')
        return {
            'type': 'ir.actions.act_window', 'name': _('Customer delivery receipts'),
            'res_model': 'mg.maritime.delivery.receipt', 'view_mode': 'list,form',
            'domain': [('shipment_id', '=', self.id), ('company_id', '=', self.company_id.id)],
            'context': {'default_shipment_id': self.id},
        }


class MaritimeDeliveryReceipt(models.Model):
    _name = 'mg.maritime.delivery.receipt'
    _description = 'Reviewed Maritime Customer Delivery Receipt'
    _check_company_auto = True
    _rec_name = 'document_id'
    _order = 'received_at desc, id desc'

    shipment_id = fields.Many2one('mg.shipment', required=True, check_company=True, readonly=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='shipment_id.company_id', store=True, index=True)
    line_id = fields.Many2one('mg.shipment.line', required=True, check_company=True, ondelete='restrict', index=True)
    leg_id = fields.Many2one('mg.shipment.leg', required=True, check_company=True, ondelete='restrict')
    document_id = fields.Many2one('mg.shipment.document', string='Signed receipt document', required=True,
                                  check_company=True, ondelete='restrict')
    receipt_key = fields.Char(required=True, readonly=True, copy=False)
    evidence_checksum = fields.Char(required=True, readonly=True, copy=False)
    receiver_id = fields.Many2one('res.partner', string='Receiving party', required=True,
                                  check_company=True, ondelete='restrict')
    received_at = fields.Datetime(string='Actual receipt time', required=True)
    quantity = fields.Float(string='Received quantity', required=True, digits='Product Unit')
    uom_id = fields.Many2one(related='line_id.uom_id')
    state = fields.Selection(
        [('draft', 'Draft'), ('confirmed', 'Confirmed'), ('void', 'Voided')],
        default='draft', required=True, copy=False, readonly=True, index=True,
    )
    reviewer_id = fields.Many2one('res.users', string='Reviewed by', readonly=True, copy=False, ondelete='restrict')
    reviewed_at = fields.Datetime(string='Reviewed on', readonly=True, copy=False)

    _document_once = models.Constraint(
        'UNIQUE(line_id, receipt_key)',
        'This receipt number was already recorded for this cargo line.')

    _file_once = models.Constraint(
        'UNIQUE(line_id, evidence_checksum)',
        'This receipt file was already recorded for this cargo line.')

    @api.model_create_multi
    def create(self, vals_list):
        result_vals = []
        shipment_model = self.env['mg.shipment']
        shipment_ids = set()
        for supplied in vals_list:
            if SERVER_FIELDS.intersection(supplied) or any('default_' + f in self.env.context for f in SERVER_FIELDS):
                raise AccessError(_('Receipt review fields are controlled by the workflow.'))
            values = dict(supplied)
            if not values.get('shipment_id'):
                values['shipment_id'] = self.env.context.get('default_shipment_id')
            if not values.get('shipment_id'):
                raise ValidationError(_('Select the source shipment before recording a receipt.'))
            shipment_ids.add(values['shipment_id'])
            document = self.env['mg.shipment.document'].browse(values.get('document_id', False)).exists()
            if not document:
                raise ValidationError(_('Select the original signed receipt document.'))
            document.check_access('read')
            key = normalize('NFKC', document.name or '').strip().casefold()
            if not key:
                raise ValidationError(_('The signed receipt document must have a document number.'))
            attachment = document.attachment_id
            attachment.check_access('read')
            if not attachment.checksum or not attachment.file_size:
                raise ValidationError(_('The signed receipt file must not be empty.'))
            values.update(receipt_key=key, evidence_checksum=attachment.checksum, state='draft')
            result_vals.append(values)
        shipments = shipment_model.browse(sorted(shipment_ids))
        shipments._lock_operations()
        created = super().create(result_vals)
        for receipt in created:
            receipt._validate_source(receipt.shipment_id._mg_receipt_final_leg())
        shipments._touch_operation_revision()
        return created

    def write(self, vals):
        raise AccessError(_('Receipt facts are append-only; void the incorrect receipt and create a new record.'))

    def unlink(self):
        raise AccessError(_('Delivery receipt history cannot be deleted.'))

    def _validate_source(self, final_leg, *, allow_delivered=False):
        self.ensure_one()
        shipment = self.shipment_id
        shipment.check_access('read')
        self.line_id.check_access('read')
        self.leg_id.check_access('read')
        self.document_id.check_access('read')
        attachment = self.document_id.attachment_id
        attachment.check_access('read')
        if (not shipment.mg_customer_receipt_required or not shipment.maritime_cargo
                or shipment.state not in (('in_transit', 'delivered') if allow_delivered else ('in_transit',))):
            raise UserError(_('Receipts apply only to enabled maritime shipments in transit.'))
        if (self.line_id.shipment_id != shipment or not final_leg or self.leg_id != final_leg
                or final_leg.destination_id != shipment.destination_id or not final_leg.actual_end):
            raise ValidationError(_('Use a cargo line from this shipment and its completed final leg to the consignee destination.'))
        if (not shipment.consignee_id or self.receiver_id != shipment.consignee_id
                or self.received_at < final_leg.actual_end or self.received_at > fields.Datetime.now()):
            raise ValidationError(_('The receiving party must match the consignee and the receipt time must follow actual arrival.'))
        if (self.document_id.shipment_id != shipment or self.document_id.document_type != 'pod'
                or attachment.public or attachment.res_model != 'mg.shipment' or attachment.res_id != shipment.id
                or attachment.type != 'binary' or not attachment.checksum or not attachment.file_size):
            raise ValidationError(_('Use a private, nonempty signed receipt file attached to this shipment, not a discharge document.'))
        if (not isfinite(self.quantity) or self.uom_id.compare(self.quantity, 0) <= 0
                or self.uom_id.compare(self.quantity, self.line_id.quantity) > 0
                or abs(self.quantity - float_round(self.quantity, precision_rounding=self.uom_id.rounding)) > 1e-9):
            raise ValidationError(_('Enter a positive quantity in this line’s unit of measure and within its declared quantity.'))

    def action_confirm(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group(REVIEWER) or self.create_uid == self.env.user:
            raise AccessError(_('A different, authorized reviewer must confirm the customer receipt.'))
        shipment = self.shipment_id
        shipment._lock_operations()
        self.invalidate_recordset(['state'])
        if self.state == 'confirmed':
            return True
        if self.state != 'draft':
            raise UserError(_('Only a draft receipt can be confirmed.'))
        self._validate_source(shipment._mg_receipt_final_leg())
        other = self.search([('line_id', '=', self.line_id.id), ('state', '=', 'confirmed')])
        total = sum(other.mapped('quantity')) + self.quantity
        if self.uom_id.compare(total, self.line_id.quantity) > 0:
            raise ValidationError(_('The total confirmed quantity exceeds the shipment line quantity.'))
        shipment._touch_operation_revision()
        return super().write({'state': 'confirmed', 'reviewer_id': self.env.uid, 'reviewed_at': fields.Datetime.now()})

    def action_void(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group(REVIEWER) or self.create_uid == self.env.user:
            raise AccessError(_('A different, authorized reviewer must void the customer receipt.'))
        shipment = self.shipment_id
        shipment._lock_operations()
        self.invalidate_recordset(['state'])
        if self.state != 'draft' or shipment.state != 'in_transit':
            raise UserError(_('Only an unconfirmed receipt for a shipment in transit can be voided.'))
        shipment._touch_operation_revision()
        return super().write({'state': 'void', 'reviewer_id': self.env.uid, 'reviewed_at': fields.Datetime.now()})
