from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    route_id = fields.Many2one(required=False)
    mg_dispatch_plan_id = fields.Many2one(
        'mg.road.dispatch.plan', string='Source address plan', readonly=True,
        copy=False, index=True, check_company=True, ondelete='restrict')
    mg_plan_stop_ids = fields.One2many(related='mg_dispatch_plan_id.stop_ids', compute_sudo=False)
    mg_plan_order_ids = fields.Many2many(related='mg_dispatch_plan_id.order_ids', compute_sudo=False)
    mg_plan_picking_ids = fields.Many2many('stock.picking', compute='_compute_mg_plan_pickings',
                                          string='Source loading transfers')
    mg_plan_payload_kg = fields.Float(related='mg_dispatch_plan_id.payload_kg', compute_sudo=False,
                                      string='Verified source weight (kg)')
    mg_plan_distance_km = fields.Float(related='mg_dispatch_plan_id.distance_km', compute_sudo=False,
                                       string='Measured road distance (km)')

    _one_address_plan = models.Constraint(
        'UNIQUE(mg_dispatch_plan_id)', 'The address plan already has a native trip draft.')
    _requires_origin = models.Constraint(
        'CHECK((route_id IS NOT NULL) <> (mg_dispatch_plan_id IS NOT NULL))',
        'Use either a legacy route or an address plan.')

    @api.depends('mg_dispatch_plan_id.order_ids.mg_loading_picking_id')
    def _compute_mg_plan_pickings(self):
        for trip in self:
            trip.mg_plan_picking_ids = trip.mg_dispatch_plan_id._mg_draft_source_pickings()

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_mg_dispatch_plan_id' in self.env.context or any(
                'mg_dispatch_plan_id' in vals for vals in vals_list):
            raise AccessError(_('Create an address trip from its source plan.'))
        if any(not vals.get('route_id', self.env.context.get('default_route_id')) for vals in vals_list):
            raise ValidationError(_('Legacy trips require a predefined route.'))
        return super().create(vals_list)

    @api.model
    def _mg_create_plan_draft(self, plan, resources):
        clean = {key: value for key, value in self.env.context.items() if not key.startswith('default_')}
        return super(Trip, self.with_context(clean)).create(dict(
            resources, company_id=plan.company_id.id, route_id=False, mg_dispatch_plan_id=plan.id))

    def write(self, vals):
        if 'mg_dispatch_plan_id' in vals or (vals and self.filtered('mg_dispatch_plan_id')):
            raise AccessError(_('The address trip draft is read-only.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _unlink_except_address_draft(self):
        if self.filtered('mg_dispatch_plan_id'):
            raise AccessError(_('Keep the address trip draft with its source plan.'))

    def _check_operator(self):
        if self.filtered('mg_dispatch_plan_id'):
            raise ValidationError(_('The address trip draft cannot yet be assigned or dispatched.'))
        return super()._check_operator()

    def _validate_readiness(self):
        if self.filtered('mg_dispatch_plan_id'):
            raise ValidationError(_('The address trip draft cannot yet be assigned or dispatched.'))
        return super()._validate_readiness()


class Plan(models.Model):
    _inherit = 'mg.road.dispatch.plan'

    def _mg_trip_draft_scope(self):
        self.ensure_one()
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('Only transport managers can create an address trip draft.'))
        self.check_access('read')
        self.authorization_id.check_access('read')
        self.order_ids.check_access('read')
        self.order_ids.mg_loading_picking_id.check_access('read')
        self.order_ids.mg_loading_sale_id.check_access('read')
        self.stop_ids.check_access('read')
        self.stop_ids.partner_id.check_access('read')

    def action_open_native_draft(self):
        self._mg_trip_draft_scope()
        draft = self.env['mg.transport.trip'].search([('mg_dispatch_plan_id', '=', self.id)], limit=1)
        if draft:
            return self._mg_open_trip_draft(draft)
        return {'type': 'ir.actions.act_window', 'name': _('Create native trip draft'),
                'res_model': 'mg.address.trip.draft.wizard', 'view_mode': 'form', 'target': 'new',
                'context': {'default_plan_id': self.id, 'default_company_id': self.company_id.id}}

    def _mg_open_trip_draft(self, trip):
        return {'type': 'ir.actions.act_window', 'name': _('Native trip draft'),
                'res_model': 'mg.transport.trip', 'res_id': trip.id, 'view_mode': 'form'}

    def _mg_confirm_trip_draft(self, wizard):
        self._mg_trip_draft_scope()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        Trip = self.env['mg.transport.trip']
        draft = Trip.search([('mg_dispatch_plan_id', '=', self.id)], limit=1)
        if draft:
            return self._mg_open_trip_draft(draft)
        self._mg_validate_for_native_draft()
        assets = wizard.vehicle_id | wizard.trailer_id
        assets.check_access('read')
        wizard.driver_id.check_access('read')
        if (wizard.company_id != self.company_id or not all(asset.company_id == self.company_id for asset in assets)
                or wizard.driver_id.company_id != self.company_id):
            raise ValidationError(_('The planned resources must belong to the plan company.'))
        draft = Trip._mg_create_plan_draft(self, {
            'vehicle_id': wizard.vehicle_id.id, 'trailer_id': wizard.trailer_id.id,
            'driver_id': wizard.driver_id.id, 'planned_start': wizard.planned_start, 'planned_end': wizard.planned_end,
        })
        return self._mg_open_trip_draft(draft)

    def _mg_draft_source_pickings(self):
        return self.order_ids.mg_loading_picking_id

    def _mg_validate_for_native_draft(self):
        auth = self.authorization_id
        auth.lock_for_update(allow_referencing=True)
        auth.invalidate_recordset()
        auth._require_approved()
        if (not self.order_ids or self.order_ids != auth.source_order_ids
                or self.routing_state != 'ready' or not self.routed_at or self.distance_km <= 0
                or self.weight_state != 'stock_mass' or self.payload_kg <= 0
                or any(order.route_id or not order.mg_predeparture_source
                       or order.mg_loading_picking_id.state != 'done'
                       or order.mg_loading_mass_state != 'recorded' for order in self.order_ids)
                or abs(sum(self.order_ids.mapped('mg_loading_net_weight_kg')) - self.payload_kg) > 1e-6
                or any(stop.partner_id.with_context(lang=stop.address_lang).contact_address != stop.address
                       for stop in self.stop_ids)):
            raise ValidationError(_('Use a current measured address plan with verified native loading weight.'))


class DraftWizard(models.TransientModel):
    _name = 'mg.address.trip.draft.wizard'
    _description = 'Create Native Address Trip Draft'
    _check_company_auto = True

    plan_id = fields.Many2one('mg.road.dispatch.plan', check_company=True, required=True, ondelete='cascade')
    company_id = fields.Many2one('res.company', required=True)
    vehicle_id = fields.Many2one('fleet.vehicle', required=True, check_company=True)
    trailer_id = fields.Many2one('fleet.vehicle', check_company=True)
    driver_id = fields.Many2one('mg.transport.driver', required=True, check_company=True)
    planned_start = fields.Datetime(required=True)
    planned_end = fields.Datetime(required=True)

    def action_create_draft(self):
        self.ensure_one()
        self.check_access('read')
        return self.plan_id._mg_confirm_trip_draft(self)


class TripStop(models.Model):
    _inherit = 'mg.transport.trip.stop'

    @api.constrains('trip_id')
    def _mg_require_legacy_trip(self):
        if self.trip_id.filtered('mg_dispatch_plan_id'):
            raise ValidationError(_('Address draft stops come from the linked plan.'))


class TripLoad(models.Model):
    _inherit = 'mg.transport.load'

    @api.constrains('trip_id')
    def _mg_require_legacy_trip(self):
        if self.trip_id.filtered('mg_dispatch_plan_id'):
            raise ValidationError(_('Address draft cargo comes from the linked loading transfers.'))
