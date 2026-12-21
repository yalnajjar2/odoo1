from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Company(models.Model):
    _inherit = 'res.company'

    mg_internal_assignment_enabled = fields.Boolean(
        string='Enable reviewed internal assignment', default=False, groups='base.group_system')


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    mg_internal_assignment_review_id = fields.Many2one('mg.internal.dispatch.review',
        readonly=True, copy=False, check_company=True, ondelete='restrict', string='Applied readiness review')
    mg_internal_assigned_by = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict',
                                            string='Assigned by')
    mg_internal_assigned_at = fields.Datetime(readonly=True, copy=False, string='Assigned at')
    mg_internal_driver_verified_at = fields.Datetime(readonly=True, copy=False)
    mg_internal_assignment_allowed = fields.Boolean(compute='_compute_internal_assignment_allowed')

    @api.depends('mg_internal_trip_order_id', 'company_id.mg_internal_assignment_enabled')
    @api.depends_context('uid')
    def _compute_internal_assignment_allowed(self):
        manager = self.env.user.has_group('mg_land_transport.group_transport_manager')
        for trip in self:
            trip.mg_internal_assignment_allowed = bool(manager and trip.mg_internal_trip_order_id
                and trip.company_id.sudo().mg_internal_assignment_enabled)

    @api.model
    def _mg_assignment_fields(self):
        return {'mg_internal_assignment_review_id', 'mg_internal_assigned_by',
                'mg_internal_assigned_at', 'mg_internal_driver_verified_at', 'mg_internal_assignment_allowed'}

    @api.model_create_multi
    def create(self, vals_list):
        fields_owned = self._mg_assignment_fields()
        if any(fields_owned & vals.keys() for vals in vals_list) or any(
                f'default_{field}' in self.env.context for field in fields_owned):
            raise AccessError(_('Use the reviewed assignment action to record internal assignment.'))
        return super().create(vals_list)

    def write(self, vals):
        if self._mg_assignment_fields() & vals.keys():
            raise AccessError(_('Use the reviewed assignment action to record internal assignment.'))
        return super().write(vals)

    def action_mg_assign_reviewed_internal(self):
        self.ensure_one()
        self.check_access('write')
        if not self.mg_internal_trip_order_id:
            raise ValidationError(_('This action is only for reviewed internal transfers.'))
        plan = self.mg_dispatch_plan_id
        plan._mg_trip_draft_scope()  # Transport manager + Inventory and access to original documents.
        if not self.env.user.has_group('fleet.fleet_group_user'):
            raise AccessError(_('Fleet access is required to assign an internal trip.'))
        plan.lock_for_update(allow_referencing=True)
        # Align with draft and precheck order: plan -> loading picking -> trip.
        self.mg_internal_trip_order_id.mg_internal_loading_id.lock_for_update(allow_referencing=True)
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'assigned' and self.mg_internal_assignment_review_id:
            return True  # Retry does not advance any revisions or change the original evidence.
        if self.state != 'draft':
            raise ValidationError(_('Only an internal trip draft can be assigned.'))
        if not self.company_id.sudo().mg_internal_assignment_enabled:
            raise ValidationError(_('Reviewed internal assignment is disabled for this company.'))
        review = self.env['mg.internal.dispatch.review'].search(
            [('trip_id', '=', self.id), ('company_id', '=', self.company_id.id), ('slot', '=', 1),
             ('state', '=', 'reviewed')], limit=1)
        if not review:
            raise ValidationError(_('An active completed independent review is required.'))
        review.lock_for_update(allow_referencing=True)
        assets = self._mg_lock_trip_resources()  # Shared with the legacy allocator.
        assets.check_access('write')
        self.driver_id.check_access('write')
        self.company_id.lock_for_update(allow_referencing=True)
        self.company_id.invalidate_recordset(['mg_internal_assignment_enabled'])
        if not self.company_id.sudo().mg_internal_assignment_enabled:
            raise ValidationError(_('Reviewed internal assignment is disabled for this company.'))
        assets.invalidate_recordset()
        self.driver_id.invalidate_recordset()
        load_lines = self.load_ids.order_line_id.sorted('id')
        load_lines.lock_for_update()
        # This checks live occupancy including trips outside the actor's record visibility.
        # It must run before advancing driver.write_date, which is part of the review snapshot.
        review._mg_require_current_review()
        load_lines._touch_allocation()
        self._mg_advance_trip_resource_revisions(assets)
        self.driver_id.flush_recordset(['write_date'])
        return self._mg_apply_trip_transition('assigned', {
            'mg_internal_assignment_review_id': review.id,
            'mg_internal_assigned_by': self.env.uid,
            'mg_internal_assigned_at': fields.Datetime.now(),
            'mg_internal_driver_verified_at': self.driver_id.write_date,
        })
