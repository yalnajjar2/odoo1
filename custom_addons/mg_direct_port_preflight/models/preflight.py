from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class DirectReviewPolicy(models.Model):
    _name = 'mg.direct.port.review.policy'
    _description = 'Port Direct Transfer Review Policy'
    _rec_name = 'port_id'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    port_id = fields.Many2one('mg.location', required=True, check_company=True, ondelete='restrict')
    review_enabled = fields.Boolean(default=False, string='Enable document review only')
    reference = fields.Char(string='Document review policy reference')
    _once = models.Constraint('UNIQUE(company_id, port_id)', 'Only one review setting per company and port.')

    @api.constrains('port_id', 'company_id', 'review_enabled', 'reference')
    def _mg_check_review_policy(self):
        for row in self:
            if row.port_id.kind != 'port' or row.port_id.company_id != row.company_id:
                raise ValidationError(_('Use a port owned by the configured company.'))
            if row.review_enabled and not (row.reference or '').strip():
                raise ValidationError(_('Document the local review policy before enabling review.'))


class Tally(models.Model):
    _inherit = 'mg.port.discharge.tally'

    def action_mg_direct_review_requests(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('Direct transfer review requests'),
                'res_model': 'mg.direct.port.review', 'view_mode': 'list,form',
                'domain': [('tally_id', '=', self.id)], 'context': {'default_tally_id': self.id}}


class DirectReview(models.Model):
    _name = 'mg.direct.port.review'
    _description = 'Preflight for Direct Ship-to-Truck Transfer'
    _rec_name = 'reference'
    _check_company_auto = True
    _order = 'id desc'

    tally_id = fields.Many2one('mg.port.discharge.tally', required=True, readonly=True,
                               check_company=True, ondelete='restrict')
    company_id = fields.Many2one(related='tally_id.company_id', store=True, index=True)
    cargo_id = fields.Many2one(related='tally_id.cargo_id', store=True, index=True)
    port_id = fields.Many2one(related='tally_id.arrival_id.port_id')
    unit_id = fields.Many2one(related='tally_id.unit_id')
    sea_revision_id = fields.Many2one('mg.external.sea.revision', required=True, check_company=True, ondelete='restrict')
    release_id = fields.Many2one('mg.port.documentary.release', required=True, check_company=True, ondelete='restrict')
    carrier_id = fields.Many2one('res.partner', required=True, check_company=True, ondelete='restrict')
    carrier_reference = fields.Char(required=True, string='Carrier and applicable permit reference')
    destination_id = fields.Many2one('stock.warehouse', required=True, check_company=True, ondelete='restrict')
    quay_reference = fields.Char(required=True, string='Quay and handling point reference')
    reference = fields.Char(required=True, string='Direct transfer request reference')
    reason = fields.Text(required=True)
    cargo_kind = fields.Selection([('bulk', 'Unpacked bulk'), ('packaged', 'Packaged cargo')], required=True)
    packing_id = fields.Many2one('mg.shipment.document', check_company=True, ondelete='restrict', string='Original packing list')
    package_reference = fields.Char(string='Proposed package identifiers')
    quantity = fields.Float(required=True, digits='Product Unit')
    window_start = fields.Datetime(required=True)
    window_end = fields.Datetime(required=True)
    state = fields.Selection([('recorded', 'Recorded'), ('stock_reviewed', 'Inventory review recorded'),
                              ('reviewed', 'Both document reviews recorded'), ('withdrawn', 'Withdrawn')],
                             readonly=True, required=True)
    stock_review_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    stock_review_at = fields.Datetime(readonly=True)
    transport_review_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    transport_review_at = fields.Datetime(readonly=True)
    withdrawn_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    withdrawn_at = fields.Datetime(readonly=True)
    stock_review_snapshot = fields.Json(readonly=True)
    warehouse_quantity = fields.Float(compute='_compute_review_quantities')
    unplanned_quantity = fields.Float(compute='_compute_review_quantities')
    _reference_once = models.Constraint('UNIQUE(company_id, reference)', 'The direct transfer request reference must be unique.')

    @api.depends('stock_review_snapshot')
    def _compute_review_quantities(self):
        for row in self:
            snap = row.stock_review_snapshot or {}
            row.warehouse_quantity = snap.get('warehouse_quantity', 0)
            row.unplanned_quantity = snap.get('unplanned_quantity', 0)

    @api.model
    def _mg_require_preflight_roles(self):
        if not self.env['mg.port.receipt.evidence']._mg_port_role():
            raise AccessError(_('Direct port review requires Logistics, Inventory and Purchase access.'))

    @api.model
    @api.private
    def _mg_lock_tally(self, tally):
        self._mg_require_preflight_roles()
        tally.ensure_one()
        tally.check_access('read')
        shipment = tally.shipment_id
        shipment._lock_operations()
        tally.cargo_id.lock_for_update(allow_referencing=True)
        tally.invalidate_recordset()
        if (not shipment.active or shipment.state == 'cancelled' or not tally.company_id
                or tally.company_id not in self.env.companies or tally.stage != 'final'):
            raise ValidationError(_('A current final discharge tally is required.'))
        latest = tally.search([('arrival_id', '=', tally.arrival_id.id), ('cargo_id', '=', tally.cargo_id.id)],
                              order='revision desc', limit=1)
        if latest != tally:
            raise ValidationError(_('A current final discharge tally is required.'))

    def _mg_documentary_scope(self):
        self.ensure_one()
        leg = self.tally_id.arrival_id.leg_id
        sea, release = self.sea_revision_id, self.release_id
        for record in (sea, release, self.carrier_id, self.destination_id):
            record.check_access('read')
        latest = sea.search([('leg_id', '=', leg.id), ('status', '=', 'filed')], order='revision desc', limit=1)
        if (sea != latest or sea.event_kind != 'shipped' or sea.waybill_id != self.tally_id.bill_id
                or sea.departed_at > self.tally_id.arrival_id.arrived_at):
            raise ValidationError(_('Use the current filed external voyage and same bill of lading.'))
        release.invalidate_recordset()
        release._check_scope(require_all=True)
        now = fields.Datetime.now()
        if (release.leg_id != leg or release.transport_id != self.tally_id.bill_id or release.port_id != self.port_id
                or not release.effective or not self.window_start or self.window_start < now
                or not self.window_end or self.window_end <= self.window_start or self.window_end >= release.valid_until):
            raise ValidationError(_('The proposed time window must be covered by valid documentary release for this bill.'))
        if (self.destination_id.company_id != self.company_id
                or self.destination_id == self.tally_id.shipment_id.mg_port_warehouse_id
                or not self.carrier_id.active):
            raise ValidationError(_('Select an active proposed carrier and a distinct warehouse of this company.'))
        if any(not (v or '').strip() for v in (self.carrier_reference, self.quay_reference, self.reference, self.reason)):
            raise ValidationError(_('Enter the proposed carrier permit, handling point, request reference and reason.'))
        if self.cargo_kind == 'packaged':
            doc = self.packing_id
            doc.check_access('read')
            if (not doc or doc.shipment_id != self.tally_id.shipment_id or doc.document_type != 'packing'
                    or not (self.package_reference or '').strip()):
                raise ValidationError(_('Packaged cargo requires the original packing list and package identifiers.'))
            doc.attachment_id.check_access('read')
            if doc.attachment_id.public or doc.attachment_id.type != 'binary' or not doc.attachment_id.file_size:
                raise ValidationError(_('Packaged cargo requires the original packing list and package identifiers.'))

    def _mg_warehouse_basis(self):
        self.ensure_one()
        cargo = self.cargo_id
        # This narrow read just checks the authorized shipment/source and does not expose unrelated allocations.
        allocation_model = self.env['mg.port.goods.allocation'].sudo()
        allocations = allocation_model.search([('shipment_line_id', '=', cargo.id)])
        if len(allocations) != 1:
            raise ValidationError(_('Automated review requires one exclusive native purchase allocation.'))
        line = allocations.purchase_line_id.with_env(self.env)
        line.check_access('read')
        line.lock_for_update()
        line.invalidate_recordset()
        if allocation_model.search_count([('purchase_line_id', '=', line.id)]) != 1:
            raise ValidationError(_('Automated review requires one exclusive native purchase allocation.'))
        warehouse = cargo.shipment_id.mg_port_warehouse_id
        warehouse.check_access('read')
        if not warehouse or warehouse.company_id != self.company_id or line.order_id.state != 'purchase':
            raise ValidationError(_('Use a confirmed goods purchase and the original company port warehouse.'))
        all_moves = self.env['stock.move'].sudo().search([
            ('purchase_line_id', '=', line.id), ('company_id', '=', self.company_id.id),
        ], order='id')
        all_moves.sorted('id').lock_for_update(allow_referencing=True)
        all_moves.invalidate_recordset()
        moves = all_moves.filtered(lambda move: move.state != 'cancel')
        if any(m.origin_returned_move_id or m.picking_type_id != warehouse.in_type_id
               or m.location_id.usage != 'supplier'
               or m.location_dest_id not in (warehouse.lot_stock_id | warehouse.wh_input_stock_loc_id)
               or not m.product_uom._has_common_reference(cargo.uom_id) or m.product_id != cargo.product_id
               for m in moves):
            raise ValidationError(_('A native warehouse commitment is ambiguous; document it before review.'))
        split = [[m.id, m.state, m.product_uom._compute_quantity(
                    m.quantity if m.state == 'done' else m.product_uom_qty, cargo.uom_id, round=False)]
                 for m in moves]
        warehouse_qty = sum(item[2] for item in split)
        # Limit to the quantity actually discharged, allocated to goods and declared on the shipment.
        ceiling = min(self.tally_id.discharged_qty, cargo.quantity,
                      allocations.purchase_uom_id._compute_quantity(allocations.quantity, cargo.uom_id, round=False))
        return {'warehouse_quantity': warehouse_qty, 'ceiling': ceiling, 'moves': split,
                'unplanned_quantity': max(0, ceiling - warehouse_qty)}

    @api.model_create_multi
    def create(self, vals_list):
        keys = {'tally_id', 'sea_revision_id', 'release_id', 'carrier_id', 'carrier_reference',
                'destination_id', 'quay_reference', 'reference', 'reason', 'cargo_kind', 'packing_id',
                'package_reference', 'quantity', 'window_start', 'window_end'}
        if len(vals_list) != 1 or vals_list[0].keys() - keys:
            raise AccessError(_('Record one proposal without supplying clearance or decision fields.'))
        vals = dict(vals_list[0])
        tally = self.env['mg.port.discharge.tally'].browse(vals.get('tally_id') or self.env.context.get('default_tally_id'))
        self._mg_lock_tally(tally)
        clean = {key: value for key, value in self.env.context.items() if not key.startswith('default_')}
        row = super(DirectReview, self.with_context(clean)).create(dict(vals, tally_id=tally.id, state='recorded'))
        row._mg_documentary_scope()
        if not isfinite(row.quantity) or row.unit_id.compare(row.quantity, 0) <= 0:
            raise ValidationError(_('Enter a positive quantity in the original cargo unit.'))
        tally.shipment_id._touch_operation_revision()
        return row

    def write(self, vals):
        raise AccessError(_('Recorded direct transfer proposals are read-only.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_history(self):
        raise AccessError(_('Keep the original direct transfer proposal.'))

    @api.private
    def _mg_review_other_evidence_quantity(self):
        return 0.0

    def _mg_preflight_reviews(self, group):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group(group) or self.env.user == self.create_uid:
            raise AccessError(_('A different authorized reviewer is required.'))
        self._mg_lock_tally(self.tally_id)
        self.lock_for_update()
        self.invalidate_recordset()
        self._mg_documentary_scope()
        policy = self.env['mg.direct.port.review.policy'].search([
            ('company_id', '=', self.company_id.id), ('port_id', '=', self.port_id.id)], limit=1)
        policy.lock_for_update(allow_referencing=True)
        policy.invalidate_recordset()
        if not policy.review_enabled:
            raise ValidationError(_('Document review for this company and port is disabled.'))
        if self.cargo_kind != 'bulk' or self.cargo_id.hazardous or self.cargo_id.product_id.tracking != 'none':
            raise ValidationError(_('Packaged, tracked or hazardous cargo requires separate native evidence and is not reviewable here.'))
        snap = self._mg_warehouse_basis()
        others = self.search([('cargo_id', '=', self.cargo_id.id), ('id', '!=', self.id),
                              ('state', 'in', ['stock_reviewed', 'reviewed'])])
        proposed = self.quantity + sum(others.mapped('quantity')) + self._mg_review_other_evidence_quantity()
        if proposed > snap['unplanned_quantity'] + 1e-9:
            raise ValidationError(_('The proposal exceeds discharged goods not already committed to the warehouse or another document review.'))
        snap['policy'] = [policy.id, policy.reference]
        return snap

    def action_stock_review(self):
        snap = self._mg_preflight_reviews('mg_direct_port_preflight.group_direct_stock_reviewer')
        if self.state != 'recorded':
            raise ValidationError(_('Only a recorded proposal can enter Inventory review.'))
        result = super().write({'state': 'stock_reviewed', 'stock_review_by': self.env.uid,
                                'stock_review_at': fields.Datetime.now(), 'stock_review_snapshot': snap})
        self.tally_id.shipment_id._touch_operation_revision()
        return result

    def action_transport_review(self):
        snap = self._mg_preflight_reviews('mg_direct_port_preflight.group_direct_transport_reviewer')
        if self.state != 'stock_reviewed' or self.stock_review_by == self.env.user:
            raise ValidationError(_('Transport review requires a separate actor after Inventory review.'))
        if self.stock_review_snapshot != snap:
            raise ValidationError(_('The warehouse or policy evidence changed; submit a new proposal.'))
        result = super().write({'state': 'reviewed', 'transport_review_by': self.env.uid,
                                'transport_review_at': fields.Datetime.now()})
        self.tally_id.shipment_id._touch_operation_revision()
        return result

    def action_withdraw(self):
        self.ensure_one()
        self._mg_require_preflight_roles()
        self.check_access('write')
        if self.create_uid != self.env.user and not self.env.user.has_group(
                'mg_direct_port_preflight.group_direct_stock_reviewer'):
            raise AccessError(_('Only the author or Inventory reviewer can withdraw a proposal.'))
        self.tally_id.shipment_id._lock_operations()
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'withdrawn':
            return True
        result = super().write({'state': 'withdrawn', 'withdrawn_by': self.env.uid,
                                'withdrawn_at': fields.Datetime.now()})
        self.tally_id.shipment_id._touch_operation_revision()
        return result
