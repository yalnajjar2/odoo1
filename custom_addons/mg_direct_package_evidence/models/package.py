from math import isfinite
import re

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


_PACKAGE_KEY = re.compile(r'[A-Z0-9][A-Z0-9./_-]{0,79}')


class DirectReview(models.Model):
    _inherit = 'mg.direct.port.review'

    @api.private
    def _mg_review_other_evidence_quantity(self):
        return super()._mg_review_other_evidence_quantity() + sum(self.env['mg.direct.package.evidence'].search([
            ('cargo_id', '=', self.cargo_id.id), ('slot', '=', 1),
        ]).mapped('quantity'))

    def action_mg_package_evidence(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('Packing list evidence'),
                'res_model': 'mg.direct.package.evidence', 'view_mode': 'list,form',
                'domain': [('request_id', '=', self.id)],
                'context': {'default_request_id': self.id}}


class PackageEvidence(models.Model):
    _name = 'mg.direct.package.evidence'
    _description = 'Direct Transfer Packing List Evidence'
    _rec_name = 'package_ref'
    _check_company_auto = True
    _order = 'id desc'

    request_id = fields.Many2one('mg.direct.port.review', readonly=True, required=True,
                                 check_company=True, ondelete='restrict')
    company_id = fields.Many2one(related='request_id.company_id', store=True, index=True)
    shipment_id = fields.Many2one(related='request_id.tally_id.shipment_id', store=True, index=True)
    packing_id = fields.Many2one(related='request_id.packing_id')
    cargo_id = fields.Many2one(related='request_id.cargo_id', store=True, index=True)
    unit_id = fields.Many2one(related='request_id.unit_id')
    package_ref = fields.Char(required=True, string='Original package identifier')
    packing_row_ref = fields.Char(required=True, string='Packing list row reference')
    lot_ref = fields.Char(string='Documented lot or batch')
    handling_ref = fields.Char(required=True, string='Quay observation reference')
    observed_at = fields.Datetime(required=True)
    quantity = fields.Float(required=True, digits='Product Unit', string='Measured cargo quantity')
    net_kg = fields.Float(required=True, digits=(16, 3), string='Measured net weight (kg)')
    gross_kg = fields.Float(required=True, digits=(16, 3), string='Measured gross weight (kg)')
    package_key = fields.Char(readonly=True, required=True)
    slot = fields.Integer(readonly=True, required=True)
    warehouse_snapshot = fields.Json(readonly=True)
    state = fields.Selection([('recorded', 'Recorded'), ('verified', 'Packing evidence reviewed'),
                              ('superseded', 'Superseded')],
                             required=True, readonly=True)
    verified_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    verified_at = fields.Datetime(readonly=True)
    superseded_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    superseded_at = fields.Datetime(readonly=True)
    _one_package = models.Constraint('UNIQUE(shipment_id, package_key, slot)',
                                    'Only one active evidence record per shipment package identifier.')

    @api.model
    @api.private
    def _mg_check_pack_scope(self, request):
        request.ensure_one()
        request.check_access('read')
        request._mg_lock_tally(request.tally_id)
        request.lock_for_update(allow_referencing=True)
        request.invalidate_recordset()
        if request.state != 'recorded' or request.cargo_kind != 'packaged':
            raise ValidationError(_('Use a recorded packaged-cargo proposal only.'))
        request._mg_documentary_scope()
        policy = self.env['mg.direct.port.review.policy'].search([
            ('company_id', '=', request.company_id.id), ('port_id', '=', request.port_id.id)], limit=1)
        policy.lock_for_update(allow_referencing=True)
        policy.invalidate_recordset()
        if not policy.review_enabled:
            raise ValidationError(_('Document review for this company and port is disabled.'))

    @api.model
    def _mg_package_key(self, token):
        normalized = (token or '').strip().upper()
        if not _PACKAGE_KEY.fullmatch(normalized):
            raise ValidationError(_('Enter one original package identifier, without spaces or a list of identifiers.'))
        return normalized

    @api.model
    def _mg_check_measurements(self, request, values):
        quantity, net, gross = (values.get(f) for f in ('quantity', 'net_kg', 'gross_kg'))
        if (not all(type(v) in (float, int) and isfinite(v) and v > 0 for v in (quantity, net, gross))
                or gross < net or request.unit_id.compare(quantity, 0) <= 0):
            raise ValidationError(_('Enter positive measured quantity, net weight and gross weight at least equal to net.'))
        kg = self.env.ref('uom.product_uom_kgm')
        if request.unit_id._has_common_reference(kg):
            converted = request.unit_id._compute_quantity(quantity, kg, round=False)
            if kg.compare(converted, net):
                raise ValidationError(_('Net weight must agree with the measured cargo quantity in the original mass unit.'))
        observed = fields.Datetime.to_datetime(values.get('observed_at'))
        if (not observed or observed < request.tally_id.arrival_id.arrived_at or observed > fields.Datetime.now()
                or any(not (values.get(k) or '').strip() for k in ('handling_ref', 'packing_row_ref'))
                or request.cargo_id.product_id.tracking != 'none' and not (values.get('lot_ref') or '').strip()):
            raise ValidationError(_('Record the source packing row, actual quay observation and required lot or batch.'))

    @api.model
    @api.private
    def _mg_warehouse_check(self, request, key):
        summary = request._mg_warehouse_basis()
        # All physical receipts on the exact original purchase allocation are checked.
        # No package is ever created, renamed or moved by this comparison.
        done_ids = [row[0] for row in summary['moves'] if row[1] == 'done']
        moves = self.env['stock.move'].browse(done_ids)
        moves.check_access('read')
        lines = moves.move_line_ids.filtered(lambda line: line.quantity > 0)
        lines.check_access('read')
        lines.sorted('id').lock_for_update(allow_referencing=True)
        lines.invalidate_recordset()
        packages = lines.result_package_id
        packages.check_access('read')
        packages.sorted('id').lock_for_update(allow_referencing=True)
        packages.invalidate_recordset(['name', 'parent_package_id', 'child_package_ids'])
        rows = []
        for move in moves:
            source = lines.filtered(lambda line: line.move_id == move)
            if not source or any(not line.result_package_id or line.result_package_id.parent_package_id
                                 or line.result_package_id.child_package_ids
                                 or line.company_id != request.company_id or line.product_id != request.cargo_id.product_id
                                 or line.location_dest_id != move.location_dest_id for line in source):
                raise ValidationError(_('Native warehouse receipts lack unambiguous original package identities.'))
            for line in source.sorted('id'):
                token = self._mg_package_key(line.result_package_id.name)
                if token == key:
                    raise ValidationError(_('This package is already identified in an original warehouse receipt.'))
                rows.append([line.id, line.result_package_id.id, token, line.lot_id.id or 0, line.owner_id.id or 0])
        return {'warehouse': rows, 'basis': summary, 'packing': request.packing_id.id}

    @api.model_create_multi
    def create(self, vals_list):
        keys = {'request_id', 'package_ref', 'packing_row_ref', 'handling_ref', 'lot_ref', 'observed_at',
                'quantity', 'net_kg', 'gross_kg'}
        if len(vals_list) != 1 or vals_list[0].keys() - keys:
            raise AccessError(_('Record one package observation; review fields are protected.'))
        values = dict(vals_list[0])
        request = self.env['mg.direct.port.review'].browse(
            values.get('request_id') or self.env.context.get('default_request_id'))
        if not request:
            raise ValidationError(_('Select the packaged-cargo proposal.'))
        self._mg_check_pack_scope(request)
        key = self._mg_package_key(values.get('package_ref'))
        self._mg_check_measurements(request, values)
        basis = self._mg_warehouse_check(request, key)
        current = self.search([('shipment_id', '=', request.tally_id.shipment_id.id),
                               ('package_key', '=', key), ('slot', '=', 1)], limit=1)
        if current:
            raise ValidationError(_('This package already has active evidence on the shipment.'))
        self._mg_check_package_total(request, basis['basis']['unplanned_quantity'], extra=values['quantity'])
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        record = super(PackageEvidence, self.with_context(clean)).create(dict(values, request_id=request.id,
            package_key=key, slot=1, state='recorded', warehouse_snapshot=basis))
        request.tally_id.shipment_id._touch_operation_revision()
        return record

    def _mg_check_package_total(self, request, available, extra=0):
        active = self.search([('request_id', '=', request.id), ('slot', '=', 1)])
        all_packages = self.search([('cargo_id', '=', request.cargo_id.id), ('slot', '=', 1)])
        bulk = request.search([('cargo_id', '=', request.cargo_id.id), ('cargo_kind', '=', 'bulk'),
                               ('state', 'in', ['stock_reviewed', 'reviewed'])])
        if (sum(active.mapped('quantity')) + extra > request.quantity + 1e-9
                or sum(all_packages.mapped('quantity')) + sum(bulk.mapped('quantity')) + extra > available + 1e-9):
            raise ValidationError(_('The package quantities exceed the request or the uncommitted discharge balance.'))

    def write(self, vals):
        raise AccessError(_('Recorded packing evidence is read-only.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_pack_history(self):
        raise AccessError(_('Keep the original packing evidence.'))

    def _mg_package_reviewer(self):
        self.ensure_one()
        self.check_access('write')
        if (not self.env.user.has_group('mg_direct_package_evidence.group_packing_reviewer')
                or self.env.user in (self.create_uid | self.request_id.create_uid)):
            raise AccessError(_('An independent packing evidence reviewer is required.'))

    def action_verify(self):
        self._mg_package_reviewer()
        self._mg_check_pack_scope(self.request_id)
        self.lock_for_update()
        self.invalidate_recordset()
        if self.slot != 1:
            raise ValidationError(_('Superseded packing evidence cannot be verified.'))
        current = self._mg_warehouse_check(self.request_id, self.package_key)
        if self.warehouse_snapshot != current:
            raise ValidationError(_('Warehouse or packing source changed; record a new observation.'))
        self._mg_check_package_total(self.request_id, current['basis']['unplanned_quantity'])
        if self.state == 'verified':
            return True
        result = super().write({'state': 'verified', 'verified_by': self.env.uid, 'verified_at': fields.Datetime.now()})
        self.request_id.tally_id.shipment_id._touch_operation_revision()
        return result

    def action_supersede(self):
        self._mg_package_reviewer()
        self.request_id._mg_require_preflight_roles()
        self.request_id.tally_id.shipment_id._lock_operations()
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'superseded':
            return True
        result = super().write({'state': 'superseded', 'slot': -self.id,
                                'superseded_by': self.env.uid, 'superseded_at': fields.Datetime.now()})
        self.request_id.tally_id.shipment_id._touch_operation_revision()
        return result
