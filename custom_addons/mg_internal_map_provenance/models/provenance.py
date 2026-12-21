from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.mg_road_dispatch_plan.models.group_route import OrderedRouteResult


class DispatchPlan(models.Model):
    _inherit = 'mg.road.dispatch.plan'

    @api.private
    def _mg_log_ordered_route_result(self, stops, result):
        super()._mg_log_ordered_route_result(stops, result)
        if self.mg_internal_order_id:
            self.env['mg.internal.road.measurement']._mg_capture(self, stops, result)

    def action_mg_measurement_history(self):
        self.ensure_one()
        self._mg_trip_draft_scope()
        if not self.mg_internal_order_id:
            raise ValidationError(_('Internal transfers only.'))
        return {'type': 'ir.actions.act_window', 'name': _('Road measurement history'),
                'res_model': 'mg.internal.road.measurement', 'view_mode': 'list,form',
                'domain': [('plan_id', '=', self.id)]}


class RoadMeasurement(models.Model):
    _name = 'mg.internal.road.measurement'
    _description = 'Internal Road Planning Measurement Evidence'
    _rec_name = 'measured_at'
    _order = 'measured_at desc, id desc'
    _check_company_auto = True

    plan_id = fields.Many2one('mg.road.dispatch.plan', required=True, readonly=True,
                              check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='plan_id.company_id', store=True, index=True)
    measured_at = fields.Datetime(required=True, readonly=True)
    origin = fields.Selection([('unattributed', 'Planning result without detailed source'),
                               ('adapter', 'Parsed provider result, live validation pending')],
                              required=True, readonly=True)
    distance_km = fields.Float(required=True, readonly=True)
    duration_minutes = fields.Float(required=True, readonly=True)
    provider = fields.Char(readonly=True)
    adapter_schema = fields.Char(readonly=True)
    vehicle_profile = fields.Char(readonly=True)
    has_warnings = fields.Boolean(readonly=True)
    # A numeric route envelope only. No input address, key, raw response or name.
    source_data = fields.Json(readonly=True, groups='mg_internal_map_provenance.group_internal_map_auditor')
    _one_version = models.Constraint('UNIQUE(plan_id, measured_at)', 'This planning measurement has already been recorded.')

    @api.model_create_multi
    def create(self, values_list):
        raise AccessError(_('Road measurement evidence is created only by the planning adapter.'))

    def write(self, vals):
        raise AccessError(_('Road measurement evidence is read-only.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_measurement(self):
        raise AccessError(_('Keep the original road measurement history.'))

    @api.model
    @api.private
    def _mg_capture(self, plan, stops, result):
        if not self.env.su:
            raise AccessError(_('Only the scheduled adapter can record measurement evidence.'))
        plan.ensure_one()
        if (not plan.mg_internal_order_id or plan.routing_state != 'ready' or not plan.routed_at
                or stops != plan.stop_ids.sorted('sequence')):
            raise ValidationError(_('No matching internal planning measurement.'))
        existing = self.search([('plan_id', '=', plan.id), ('measured_at', '=', plan.routed_at)], limit=1)
        if existing:
            return existing
        data = {'stop_ids': stops.ids, 'geometry': plan.route_geometry}
        values = {'origin': 'unattributed'}
        if isinstance(result, OrderedRouteResult):
            observation = result.observation
            data.update({name: observation[name] for name in
                         ('requested', 'snapped', 'indices', 'segments', 'warning_codes')})
            values.update(origin='adapter', adapter_schema=observation['schema'],
                          provider=observation['provider'], vehicle_profile=observation['profile'],
                          has_warnings=observation['warnings_present'])
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(RoadMeasurement, self.with_context(clean)).create(dict(
            values, plan_id=plan.id, measured_at=plan.routed_at, distance_km=plan.distance_km,
            duration_minutes=plan.duration_minutes, source_data=data))
