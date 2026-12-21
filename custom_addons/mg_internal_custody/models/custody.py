from copy import deepcopy

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    @api.private
    def _mg_live_assigned_custody_snapshot(self):
        self.ensure_one()
        self._mg_precheck_scope(assigned=True)
        order = self.mg_internal_trip_order_id
        if not order:
            raise ValidationError(_('Custody evidence is restricted to assigned internal transfers.'))
        plan = self.mg_dispatch_plan_id
        plan.lock_for_update(allow_referencing=True)
        order.mg_internal_loading_id.lock_for_update(allow_referencing=True)
        order.mg_internal_receiving_id.lock_for_update(allow_referencing=True)
        order.mg_internal_receiving_id.invalidate_recordset()
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state != 'assigned' or self.actual_start or self.actual_end or self.pod_ids or self.settlement_move_id:
            raise ValidationError(_('Only an unused internal assignment can be checked.'))
        review = self.mg_internal_assignment_review_id
        if not review or not self.mg_internal_driver_verified_at:
            raise ValidationError(_('Release and independently reassign this trip before checking custody.'))
        review.check_access('read')
        review.lock_for_update(allow_referencing=True)
        review.invalidate_recordset()
        if (review.trip_id != self or review.slot != 1 or review.state != 'reviewed'
                or order.mg_internal_receiving_id.state in ('done', 'cancel')):
            raise ValidationError(_('The assignment review or destination receipt is no longer open.'))
        assets = self._mg_lock_trip_resources()
        self.company_id.lock_for_update(allow_referencing=True)
        self.company_id.invalidate_recordset()
        if not self.company_id.sudo().mg_internal_assignment_enabled:
            raise ValidationError(_('Reviewed internal assignment is disabled for this company.'))
        assets.invalidate_recordset()
        self.driver_id.invalidate_recordset()
        self.load_ids.order_line_id.sorted('id').lock_for_update()
        current = self._mg_independent_review_snapshot(assigned=True)
        expected = deepcopy(review.snapshot)
        # Only the write timestamp introduced by successful assignment is allowed.
        # All other driver and vehicle safety fields must still match the review.
        expected['driver'][-1] = fields.Datetime.to_string(self.mg_internal_driver_verified_at)
        if current != expected:
            raise ValidationError(_('Readiness evidence changed; custody cannot be confirmed.'))
        return current

    def action_mg_custody_records(self):
        self.ensure_one()
        self.check_access('read')
        if not self.mg_internal_trip_order_id:
            raise ValidationError(_('Custody evidence is restricted to assigned internal transfers.'))
        return {'type': 'ir.actions.act_window', 'name': _('Internal loading custody'),
                'res_model': 'mg.internal.loading.custody', 'view_mode': 'list,form',
                'domain': [('trip_id', '=', self.id)], 'context': {'default_trip_id': self.id}}


class Custody(models.Model):
    _name = 'mg.internal.loading.custody'
    _description = 'Independently Verified Internal Loading Custody'
    _rec_name = 'reference'
    _check_company_auto = True

    trip_id = fields.Many2one('mg.transport.trip', required=True, readonly=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='trip_id.company_id', store=True, index=True)
    review_id = fields.Many2one('mg.internal.dispatch.review', required=True, readonly=True, ondelete='restrict', check_company=True)
    reference = fields.Char(required=True)
    observed_kg = fields.Float(required=True, digits=(16, 3))
    observed_at = fields.Datetime(required=True)
    observed_package_ids = fields.Many2many('stock.package', string='Observed loading packages', required=True)
    state = fields.Selection([('recorded', 'Recorded'), ('verified', 'Verified')], required=True, readonly=True)
    checked_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    checked_at = fields.Datetime(readonly=True)
    snapshot = fields.Json(readonly=True, required=True)
    expected_kg = fields.Float(compute='_compute_summary', string='Original net cargo weight (kg)')
    loading_id = fields.Many2one('stock.picking', compute='_compute_summary', string='Original loading')
    _unique = models.Constraint('UNIQUE(review_id)', 'Only one custody record is allowed per assignment review.')

    @api.depends('snapshot')
    def _compute_summary(self):
        for record in self:
            data = record.snapshot or {}
            record.expected_kg = data.get('weight_kg', 0)
            record.loading_id = data.get('loading', False)

    @api.model_create_multi
    def create(self, values_list):
        allowed = {'trip_id', 'reference', 'observed_kg', 'observed_at', 'observed_package_ids'}
        for values in values_list:
            if set(values) - allowed:
                raise AccessError(_('Custody decision data cannot be supplied directly.'))
        # Require a single source document per operation to preserve lock order.
        if len(values_list) != 1:
            raise ValidationError(_('Record custody for one trip at a time.'))
        values = dict(values_list[0])
        trip = self.env['mg.transport.trip'].browse(values.get('trip_id') or self.env.context.get('default_trip_id'))
        if not trip:
            raise ValidationError(_('Select an assigned internal trip.'))
        snap = trip._mg_live_assigned_custody_snapshot()
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        record = super(Custody, self.with_context(clean)).create(dict(values, trip_id=trip.id,
            review_id=trip.mg_internal_assignment_review_id.id, state='recorded', snapshot=snap))
        record._mg_check_observation()
        return record

    def write(self, values):
        raise AccessError(_('Loading custody evidence is read-only after recording.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_custody_history(self):
        raise AccessError(_('Keep the original loading custody evidence.'))

    def _mg_check_observation(self):
        from math import isfinite
        from odoo.tools.float_utils import float_compare

        self.ensure_one()
        if not self.reference.strip() or not self.observed_at or self.observed_at > fields.Datetime.now():
            raise ValidationError(_('Record a real observation reference and its actual time.'))
        if self.observed_at < self.trip_id.mg_internal_assigned_at:
            raise ValidationError(_('Observe the cargo after the current assignment.'))
        expected = {line[7] for line in self.snapshot['cargo']}
        self.observed_package_ids.check_access('read')
        if 0 in expected or set(self.observed_package_ids.ids) != expected:
            raise ValidationError(_('Observed packages must match the original loading exactly.'))
        if not isfinite(self.observed_kg) or self.observed_kg <= 0 or float_compare(
                self.observed_kg, self.snapshot['weight_kg'], precision_digits=3) != 0:
            raise ValidationError(_('Observed net cargo weight must match the original loading.'))

    def _mg_current_snapshot(self):
        self.ensure_one()
        self.check_access('read')
        snap = self.trip_id._mg_live_assigned_custody_snapshot()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        if self.review_id != self.trip_id.mg_internal_assignment_review_id or self.snapshot != snap:
            raise ValidationError(_('Custody evidence belongs to a different or released assignment.'))
        self._mg_check_observation()
        return snap

    def action_verify(self):
        self.ensure_one()
        self.check_access('write')
        if (not self.env.user.has_group('mg_internal_custody.group_custody_reviewer')
                or self.create_uid == self.env.user):
            raise AccessError(_('A different authorized custody reviewer is required.'))
        self._mg_current_snapshot()
        if self.state == 'verified':
            return True
        return super().write({'state': 'verified', 'checked_by': self.env.uid, 'checked_at': fields.Datetime.now()})
