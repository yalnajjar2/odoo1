from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError


WORKSPACE_GROUP = 'mg_land_transport.group_transport_manager'


class TransportTrip(models.Model):
    _inherit = 'mg.transport.trip'

    mg_journey_attention = fields.Selection([
        ('draft', 'Complete loading evidence and independent assignment'),
        ('route_hold', 'Actual departure blocked: operational route source unverified'),
        ('destination', 'Await original receipt and independent match'),
        ('delivered', 'Delivery confirmed; financial review remains separate'),
        ('closed', 'Financial closure recorded'),
        ('cancelled', 'Trip cancelled'),
        ('unavailable', 'Workspace not available for this trip'),
    ], string='Next step', compute='_compute_mg_journey_attention', groups=WORKSPACE_GROUP)
    mg_journey_planned_minutes = fields.Float(
        related='mg_dispatch_plan_id.duration_minutes', string='Planned driving time (minutes)',
        compute_sudo=False, groups=WORKSPACE_GROUP)
    mg_journey_measured_at = fields.Datetime(
        related='mg_dispatch_plan_id.routed_at', string='Planning measurement time',
        compute_sudo=False, groups=WORKSPACE_GROUP)
    mg_journey_loading_id = fields.Many2one(
        related='mg_internal_trip_order_id.mg_internal_loading_id', string='Original loading transfer',
        compute_sudo=False, groups=WORKSPACE_GROUP)
    mg_journey_receiving_id = fields.Many2one(
        related='mg_internal_trip_order_id.mg_internal_receiving_id', string='Original destination transfer',
        compute_sudo=False, groups=WORKSPACE_GROUP)

    @api.depends('mg_internal_trip_order_id', 'state', 'actual_start', 'actual_end', 'mg_destination_match_id')
    def _compute_mg_journey_attention(self):
        for trip in self:
            status = 'unavailable'
            if trip.mg_internal_trip_order_id:
                if trip.state == 'cancelled':
                    status = 'cancelled'
                elif trip.state == 'closed':
                    status = 'closed'
                elif trip.state == 'delivered' and trip.actual_end and trip.mg_destination_match_id:
                    status = 'delivered'
                elif trip.state in ('delivered', 'in_progress'):
                    status = 'destination'
                elif trip.state == 'assigned':
                    # Mirrors the current operational gate. A numeric distance or a
                    # field assessment alone cannot authorize a real departure.
                    status = 'route_hold'
                else:
                    status = 'draft'
            trip.mg_journey_attention = status

    def _mg_journey_scope(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group(WORKSPACE_GROUP) or not self.env.user.has_group('stock.group_stock_user'):
            raise AccessError(_('Transport management and Inventory access are required.'))
        order = self.mg_internal_trip_order_id
        if not order or not self.mg_dispatch_plan_id:
            raise UserError(_('This workspace is for internal stock trips only.'))
        self.mg_dispatch_plan_id._mg_trip_draft_scope()
        order.check_access('read')
        order._mg_receipt_scope()

    def _mg_journey_open_original(self, record):
        if not record:
            raise UserError(_('There is no original record for this step yet.'))
        record.ensure_one()
        record.check_access('read')
        if record.company_id != self.company_id:
            raise AccessError(_('The original record must belong to the trip company.'))
        return {'type': 'ir.actions.act_window', 'name': record.display_name,
                'res_model': record._name, 'res_id': record.id, 'view_mode': 'form',
                'views': [(False, 'form')], 'target': 'current'}

    def action_mg_journey_workspace(self):
        self._mg_journey_scope()
        view = self.env.ref('mg_internal_journey_workspace.view_internal_journey_workspace')
        return {'type': 'ir.actions.act_window', 'name': _('Internal journey workspace'),
                'res_model': self._name, 'res_id': self.id, 'view_mode': 'form',
                'views': [(view.id, 'form')], 'target': 'current'}

    def action_mg_journey_open_loading(self):
        self._mg_journey_scope()
        return self._mg_journey_open_original(self.mg_journey_loading_id)

    def action_mg_journey_open_destination(self):
        self._mg_journey_scope()
        return self._mg_journey_open_original(self.mg_journey_receiving_id)

    def action_mg_journey_open_plan(self):
        self._mg_journey_scope()
        return self._mg_journey_open_original(self.mg_dispatch_plan_id)

    def action_mg_journey_open_receipt(self):
        self._mg_journey_scope()
        return self._mg_journey_open_original(self.mg_destination_match_id)
