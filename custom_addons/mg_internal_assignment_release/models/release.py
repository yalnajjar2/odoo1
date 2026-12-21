from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    def _mg_assignment_release_scope(self):
        self.ensure_one()
        self.check_access('write')
        if not self.mg_internal_trip_order_id:
            raise ValidationError(_('Release is only available for an internal transfer.'))
        self.mg_dispatch_plan_id._mg_trip_draft_scope()
        if not self.env.user.has_group('fleet.fleet_group_user'):
            raise AccessError(_('Fleet access is required to release an internal assignment.'))

    def action_mg_open_assignment_release(self):
        self._mg_assignment_release_scope()
        if self.state != 'assigned' or not self.mg_internal_assignment_review_id:
            raise ValidationError(_('There is no active internal assignment to release.'))
        wizard = self.env['mg.internal.assignment.release.wizard'].create({
            'trip_id': self.id, 'review_id': self.mg_internal_assignment_review_id.id, 'reason': False,
        })
        return {'type': 'ir.actions.act_window', 'name': _('Release internal assignment'),
                'res_model': wizard._name, 'res_id': wizard.id, 'view_mode': 'form', 'target': 'new'}

    def action_mg_assignment_release_history(self):
        self._mg_assignment_release_scope()
        return {'type': 'ir.actions.act_window', 'name': _('Assignment release history'),
                'res_model': 'mg.internal.assignment.release', 'view_mode': 'list,form',
                'domain': [('trip_id', '=', self.id)]}

    @api.private
    def _mg_release_internal_assignment(self, review, reason):
        self._mg_assignment_release_scope()
        review.ensure_one()
        review.check_access('read')
        reason = (reason or '').strip()
        if not reason or len(reason) > 2000:
            raise ValidationError(_('Enter a release reason of 1 to 2000 characters.'))
        order = self.mg_internal_trip_order_id
        loading, receiving = order.mg_internal_loading_id, order.mg_internal_receiving_id
        self.mg_dispatch_plan_id.lock_for_update(allow_referencing=True)
        loading.lock_for_update(allow_referencing=True)
        self.lock_for_update()
        self.invalidate_recordset()
        events = self.env['mg.internal.assignment.release']
        previous = events.search([('trip_id', '=', self.id), ('review_id', '=', review.id)], limit=1)
        if previous:
            return previous  # A replay can never release a later assignment.
        if (self.state != 'assigned' or self.mg_internal_assignment_review_id != review
                or not self.mg_internal_assigned_at or not self.mg_internal_assigned_by
                or self.actual_start or self.actual_end or self.pod_ids or self.settlement_move_id):
            raise ValidationError(_('Only the selected unused internal assignment can be released.'))
        review.lock_for_update(allow_referencing=True)
        review.invalidate_recordset()
        if review.trip_id != self or review.company_id != self.company_id or review.state != 'reviewed' or review.slot != 1:
            raise ValidationError(_('The assigned review does not match the current internal trip.'))
        assets = self._mg_lock_trip_resources()
        assets.check_access('write')
        self.driver_id.check_access('write')
        receiving.invalidate_recordset(['state'])
        loading.invalidate_recordset(['state'])
        event = events._mg_record_release({
            'trip_id': self.id, 'review_id': review.id,
            'assigned_by': self.mg_internal_assigned_by.id, 'assigned_at': self.mg_internal_assigned_at,
            'released_by': self.env.uid, 'released_at': fields.Datetime.now(), 'reason': reason,
            'loading_id': loading.id, 'receiving_id': receiving.id,
            'loading_state': loading.state, 'receiving_state': receiving.state,
        })
        # This opts out of an existing reservation, not into a new one. Retiring this
        # exact already-authorized review is the only write made with elevated rights.
        review.sudo()._mg_retire_evidence(self.env.uid)
        self._mg_advance_trip_resource_revisions(assets)
        self._mg_apply_trip_transition('draft', {
            'mg_internal_assignment_review_id': False,
            'mg_internal_assigned_by': False, 'mg_internal_assigned_at': False,
            'mg_internal_driver_verified_at': False,
        })
        return event


class Release(models.Model):
    _name = 'mg.internal.assignment.release'
    _description = 'Internal Assignment Release Evidence'
    _rec_name = 'released_at'
    _order = 'released_at desc, id desc'
    _check_company_auto = True

    trip_id = fields.Many2one('mg.transport.trip', required=True, readonly=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='trip_id.company_id', store=True, index=True)
    review_id = fields.Many2one('mg.internal.dispatch.review', required=True, readonly=True, ondelete='restrict', check_company=True)
    assigned_by = fields.Many2one('res.users', required=True, readonly=True, ondelete='restrict')
    assigned_at = fields.Datetime(required=True, readonly=True)
    released_by = fields.Many2one('res.users', required=True, readonly=True, ondelete='restrict')
    released_at = fields.Datetime(required=True, readonly=True)
    reason = fields.Text(required=True, readonly=True)
    loading_id = fields.Many2one('stock.picking', required=True, readonly=True, ondelete='restrict', check_company=True)
    receiving_id = fields.Many2one('stock.picking', required=True, readonly=True, ondelete='restrict', check_company=True)
    loading_state = fields.Char(required=True, readonly=True)
    receiving_state = fields.Char(required=True, readonly=True)
    _once = models.Constraint('UNIQUE(review_id)', 'Each internal assignment can be released only once.')

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Use the internal assignment release action.'))

    @api.private
    def _mg_record_release(self, values):
        clean = {key: val for key, val in self.env.context.items() if not key.startswith('default_')}
        return super(Release, self.with_context(clean)).create(values)

    def write(self, vals):
        raise AccessError(_('Assignment release evidence is read-only.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_release_history(self):
        raise AccessError(_('Keep assignment release history.'))


class ReleaseWizard(models.TransientModel):
    _name = 'mg.internal.assignment.release.wizard'
    _description = 'Release an Unused Internal Assignment'

    trip_id = fields.Many2one('mg.transport.trip', required=True, readonly=True, ondelete='cascade')
    review_id = fields.Many2one('mg.internal.dispatch.review', required=True, readonly=True, ondelete='cascade')
    reason = fields.Text()  # Blank on open; enforced when the action is confirmed.

    def action_release(self):
        self.ensure_one()
        self.check_access('read')
        self.trip_id._mg_release_internal_assignment(self.review_id, self.reason)
        return {'type': 'ir.actions.act_window_close'}
