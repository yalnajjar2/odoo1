from math import fsum, isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class PackageVolume(models.Model):
    _name = 'mg.address.package.volume'
    _description = 'Address Trip Package Volume Evidence'
    _check_company_auto = True
    _order = 'create_date desc, id desc'

    trip_id = fields.Many2one('mg.transport.trip', required=True, check_company=True, ondelete='restrict')
    company_id = fields.Many2one(related='trip_id.company_id', store=True, index=True)
    picking_id = fields.Many2one('stock.picking', required=True, check_company=True, ondelete='restrict')
    package_id = fields.Many2one('stock.package', required=True, check_company=True, ondelete='restrict')
    volume_m3 = fields.Float(string='Measured external volume (m³)', required=True, digits=(16, 6))
    measured_at = fields.Datetime(required=True)
    reference = fields.Char(string='Measurement reference', required=True)
    source_snapshot = fields.Json(readonly=True)
    state = fields.Selection([('submitted', 'Submitted'), ('verified', 'Verified'), ('withdrawn', 'Withdrawn')],
                             required=True, default='submitted', readonly=True)
    reviewed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    reviewed_at = fields.Datetime(readonly=True)
    active_slot = fields.Integer(readonly=True)
    withdrawn_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    withdrawn_at = fields.Datetime(readonly=True)
    withdrawal_reason = fields.Char(readonly=True)
    _one_live = models.Constraint('UNIQUE(trip_id, package_id, active_slot)',
                                  'Only one open measurement per trip and package is allowed.')

    @api.model
    def _covered_lines(self, trip, picking, package):
        trip.ensure_one()
        picking.ensure_one()
        package.ensure_one()
        if (picking not in trip.mg_dispatch_plan_id._mg_draft_source_pickings()
                or picking.company_id != trip.company_id or picking.state != 'done'):
            return self.env['stock.move.line']
        picking.check_access('read')
        package.check_access('read')
        if package.parent_package_id or package.child_package_ids:
            return self.env['stock.move.line']
        lines = picking.move_line_ids.filtered(lambda line: package in (line.package_id | line.result_package_id))
        lines.check_access('read')
        # First slice: one intact, identified package; neither loose cargo nor repacking.
        if any(line.state != 'done' or line.company_id != trip.company_id
               or line.package_id != package or line.result_package_id != package
               or line.package_history_id.parent_orig_id or line.package_history_id.parent_dest_id
               or not isfinite(line.quantity) or line.quantity <= 0 for line in lines):
            return self.env['stock.move.line']
        return lines

    @api.model
    def _line_snapshot(self, lines):
        return [[line.id, line.move_id.id, line.product_id.id, line.product_uom_id.id, line.quantity,
                 line.lot_id.id, line.owner_id.id, line.location_id.id, line.location_dest_id.id]
                for line in lines.sorted('id')]

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group('mg_address_fleet_precheck.group_package_volume'):
            raise AccessError(_('Package volume measurement access is required.'))
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        allowed = {'trip_id', 'picking_id', 'package_id', 'volume_m3', 'measured_at', 'reference'}
        safe = []
        for vals in vals_list:
            if set(vals) != allowed:
                raise ValidationError(_('Enter the trip, source, package, measurement and reference only.'))
            trip = self.env['mg.transport.trip'].browse(vals['trip_id']).exists()
            picking = self.env['stock.picking'].browse(vals['picking_id']).exists()
            package = self.env['stock.package'].browse(vals['package_id']).exists()
            if not (trip and picking and package):
                raise ValidationError(_('Select an existing trip, loading order and package.'))
            trip._mg_precheck_scope()
            trip.mg_dispatch_plan_id._mg_validate_for_native_draft()
            lines = self._covered_lines(trip, picking, package)
            val = float(vals['volume_m3'] or 0)
            measured_at = fields.Datetime.to_datetime(vals['measured_at'])
            reference = (vals['reference'] or '').strip()
            if (not lines or not isfinite(val) or val < 0.000001 or not measured_at or not picking.date_done
                    or measured_at < picking.date_done or measured_at > fields.Datetime.now() or not reference):
                raise ValidationError(_('Record a positive, referenced measurement of an intact package after loading.'))
            safe.append(dict(vals, reference=reference, state='submitted', active_slot=1,
                             source_snapshot=self._line_snapshot(lines)))
        # Populate protected technical fields using the verified user, not sudo.
        return super(PackageVolume, self.with_context(clean)).create(safe)

    def write(self, vals):
        raise AccessError(_('Measurements cannot be edited. Withdraw and submit a replacement.'))

    @api.ondelete(at_uninstall=False)
    def _prevent_evidence_deletion(self):
        raise AccessError(_('Keep package measurement history.'))

    def _check_measurement_reviewer(self):
        self.ensure_one()
        self.check_access('write')
        if (not self.env.user.has_group('stock.group_stock_manager')
                or self.create_uid == self.env.user):
            raise AccessError(_('An independent Inventory manager must review this measurement.'))
        self.trip_id._mg_precheck_scope()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()

    def action_verify(self):
        self._check_measurement_reviewer()
        if self.state != 'submitted':
            raise ValidationError(_('Only submitted measurements can be verified.'))
        self.trip_id.mg_dispatch_plan_id._mg_validate_for_native_draft()
        lines = self._covered_lines(self.trip_id, self.picking_id, self.package_id)
        if not lines or self.source_snapshot != self._line_snapshot(lines):
            raise ValidationError(_('The original loading details changed.'))
        return super().write({'state': 'verified', 'reviewed_by': self.env.uid,
                              'reviewed_at': fields.Datetime.now()})

    def action_open_withdrawal(self):
        self._check_measurement_reviewer()
        return {'type': 'ir.actions.act_window', 'name': _('Withdraw measurement'),
                'res_model': 'mg.address.package.volume.withdraw', 'view_mode': 'form',
                'target': 'new', 'context': {'default_measurement_id': self.id}}

    def action_withdraw(self, reason):
        self._check_measurement_reviewer()
        if self.state == 'withdrawn' or not isinstance(reason, str) or not reason.strip():
            raise ValidationError(_('Enter a reason to withdraw this measurement.'))
        return super().write({'state': 'withdrawn', 'active_slot': -self.id, 'withdrawal_reason': reason.strip(),
                              'withdrawn_by': self.env.uid, 'withdrawn_at': fields.Datetime.now()})


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    def action_mg_open_package_volumes(self):
        self._mg_precheck_scope()
        if not self.env.user.has_group('mg_address_fleet_precheck.group_package_volume'):
            raise AccessError(_('Package volume measurement access is required.'))
        return {'type': 'ir.actions.act_window', 'name': _('Package volume measurements'),
                'res_model': 'mg.address.package.volume', 'view_mode': 'list,form',
                'domain': [('trip_id', '=', self.id)], 'context': {'default_trip_id': self.id}}

    def _mg_volume_evidence(self):
        self.ensure_one()
        pickings = self.mg_dispatch_plan_id._mg_draft_source_pickings()
        pickings.check_access('read')
        expected = pickings.move_line_ids
        expected.check_access('read')
        if not expected:
            return None
        # Restricted to this vetted trip. No evidence metadata is returned by the precheck.
        sources = self.env['mg.address.package.volume'].sudo().search([
            ('trip_id', '=', self.id), ('company_id', '=', self.company_id.id), ('state', '=', 'verified')])
        covered = self.env['stock.move.line']
        for source in sources:
            lines = self.env['mg.address.package.volume']._covered_lines(
                self, source.picking_id.with_env(self.env), source.package_id.with_env(self.env))
            if not lines or (covered & lines) or source.source_snapshot != source._line_snapshot(lines):
                return None
            covered |= lines
        if covered == expected:
            total = round(fsum(sources.mapped('volume_m3')), 6)
            if isfinite(total) and total > 0:
                return total
        return None


class VolumeWithdrawal(models.TransientModel):
    _name = 'mg.address.package.volume.withdraw'
    _description = 'Withdraw Package Volume Evidence'

    measurement_id = fields.Many2one('mg.address.package.volume', required=True, ondelete='cascade')
    reason = fields.Char(required=True)

    def action_confirm(self):
        self.ensure_one()
        self.measurement_id.action_withdraw(self.reason)
        return {'type': 'ir.actions.act_window_close'}
