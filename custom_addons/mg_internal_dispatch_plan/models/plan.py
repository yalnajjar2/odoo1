from math import isfinite

from odoo import _, Command, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Company(models.Model):
    _inherit = 'res.company'

    mg_internal_map_enabled = fields.Boolean(string='Allow internal transfer routing', default=False,
                                              groups='base.group_system')


class RoadDispatchPlan(models.Model):
    _inherit = 'mg.road.dispatch.plan'

    authorization_id = fields.Many2one(required=False)
    company_id = fields.Many2one('res.company', related=False, compute='_compute_source_company', store=True,
                                 readonly=True, index=True)
    mg_internal_order_id = fields.Many2one('mg.transport.order', string='Internal transfer request',
        readonly=True, check_company=True, copy=False, index=True, ondelete='restrict')

    _one_internal_plan = models.Constraint(
        'UNIQUE(mg_internal_order_id)', 'An internal request can have only one address plan.')
    _one_plan_basis = models.Constraint(
        'CHECK((authorization_id IS NOT NULL) <> (mg_internal_order_id IS NOT NULL))',
        'Plans must use either a commercial approval or an internal stock request.')

    @api.depends('authorization_id.company_id', 'mg_internal_order_id.company_id')
    def _compute_source_company(self):
        for plan in self:
            plan.company_id = plan.mg_internal_order_id.company_id or plan.authorization_id.company_id

    @api.depends('authorization_id.display_name', 'mg_internal_order_id.display_name')
    def _compute_display_name(self):
        for plan in self:
            plan.display_name = plan.authorization_id.display_name if plan.authorization_id else plan.mg_internal_order_id.display_name

    def _mg_internal_source_current(self):
        self.ensure_one()
        order = self.mg_internal_order_id
        order.check_access('read')
        pick = order.mg_internal_loading_id
        if not self.env.su:
            pick._mg_internal_scope()
        pick.invalidate_recordset()
        receiving, loading_wh, receiving_wh, details = pick._mg_internal_candidates()
        if (receiving != order.mg_internal_receiving_id or loading_wh != order.mg_internal_origin_id
                or receiving_wh != order.mg_internal_destination_id or order.state != 'draft'
                or order.invoice_id or order.route_id or order.mg_loading_sale_id or order.mg_sale_order_id):
            return False
        if order.line_ids.mg_internal_move_line_id != details:
            return False
        for line in order.line_ids:
            stock_line = line.mg_internal_move_line_id
            if (line.product_id != stock_line.product_id or line.uom_id != stock_line.product_uom_id
                    or line.uom_id.compare(line.quantity, stock_line.quantity) != 0):
                return False
        # Normalize formatting in the original document language rather than the reviewer's locale.
        lang = order.create_uid.lang or 'en_US'
        return (loading_wh.partner_id.with_context(lang=lang).contact_address == order.mg_internal_origin_address
                and receiving_wh.partner_id.with_context(lang=lang).contact_address == order.mg_internal_destination_address)

    @api.model
    def _mg_cron_measurement_domain(self):
        return super()._mg_cron_measurement_domain() + [
            '|', ('mg_internal_order_id', '=', False), ('company_id.mg_internal_map_enabled', '=', True),
        ]

    def _mg_lock_measurement_source(self):
        self.ensure_one()
        if not self.mg_internal_order_id:
            return super()._mg_lock_measurement_source()
        if not self.company_id.sudo().mg_internal_map_enabled:
            return False
        return bool(self.mg_internal_order_id.mg_internal_loading_id.try_lock_for_update(allow_referencing=True))

    def _mg_measurement_source_valid(self):
        if not self.mg_internal_order_id:
            return super()._mg_measurement_source_valid()
        try:
            return self._mg_internal_source_current()
        except (AccessError, ValidationError):
            return False

    def _mg_trip_draft_scope(self):
        super()._mg_trip_draft_scope()
        for plan in self.filtered('mg_internal_order_id'):
            plan.mg_internal_order_id.mg_internal_loading_id._mg_internal_scope()
            plan.mg_internal_order_id.mg_internal_receiving_id.check_access('read')

    def _mg_draft_source_pickings(self):
        return (super()._mg_draft_source_pickings()
                | self.mg_internal_order_id.mg_internal_loading_id)

    def _mg_validate_for_native_draft(self):
        if not self.mg_internal_order_id:
            return super()._mg_validate_for_native_draft()
        order = self.mg_internal_order_id
        order.mg_internal_loading_id.lock_for_update(allow_referencing=True)
        if (not self._mg_internal_source_current() or self.order_ids != order
                or self.routing_state != 'ready' or not self.routed_at or self.distance_km <= 0
                or self.weight_state != 'stock_mass' or self.payload_kg <= 0
                or any(s.partner_id.with_context(lang=s.address_lang).contact_address != s.address
                       for s in self.stop_ids)):
            raise ValidationError(_('An internal trip draft requires verified loading, open receipt and a current measured itinerary.'))

    def action_open_pickings(self):
        self.ensure_one()
        if not self.mg_internal_order_id:
            return super().action_open_pickings()
        self._mg_trip_draft_scope()
        order = self.mg_internal_order_id
        return {'type': 'ir.actions.act_window', 'name': _('Native internal stock transfers'),
                'res_model': 'stock.picking', 'view_mode': 'list,form',
                'domain': [('id', 'in', (order.mg_internal_loading_id | order.mg_internal_receiving_id).ids)]}

    def action_open_readiness(self):
        if self.filtered('mg_internal_order_id'):
            raise ValidationError(_('Internal plan is not a departure authorization.'))
        return super().action_open_readiness()


class Order(models.Model):
    _inherit = 'mg.transport.order'

    def action_mg_open_internal_plan(self):
        self.ensure_one()
        self.check_access('read')
        load = self.mg_internal_loading_id
        if not load:
            raise ValidationError(_('Select a request from an internal stock transfer.'))
        load._mg_internal_scope()
        load.lock_for_update(allow_referencing=True)
        self.mg_internal_receiving_id.check_access('read')
        Plan = self.env['mg.road.dispatch.plan']
        plan = Plan.search([('mg_internal_order_id', '=', self.id)], limit=1)
        if not plan:
            receiving, loading_wh, receiving_wh, details = load._mg_internal_candidates()
            if (receiving != self.mg_internal_receiving_id or loading_wh != self.mg_internal_origin_id
                    or receiving_wh != self.mg_internal_destination_id
                    or self.line_ids.mg_internal_move_line_id != details):
                raise ValidationError(_('The internal source has changed; review the original warehouse transfers.'))
            mass = sum(line.quantity * line.unit_weight_kg for line in self.line_ids)
            confirmed = (bool(self.line_ids) and all(line.mg_internal_mass_state == 'verified' for line in self.line_ids)
                         and isfinite(mass) and mass > 0)
            plan = Plan._mg_create_plan_record({
                'mg_internal_order_id': self.id, 'order_ids': [Command.set(self.ids)],
                'weight_state': 'stock_mass' if confirmed else 'unknown', 'payload_kg': mass if confirmed else 0,
            })
            if not plan._mg_internal_source_current():
                raise ValidationError(_('The internal source has changed; review the original warehouse transfers.'))
            lang = self.create_uid.lang or 'en_US'
            self.env['mg.road.dispatch.stop']._mg_create_stops([
                {'plan_id': plan.id, 'sequence': pos, 'kind': kind, 'partner_id': partner.id,
                 'address': address, 'address_lang': lang, 'order_ids': [Command.set(self.ids)]}
                for pos, kind, partner, address in (
                    (10, 'load', loading_wh.partner_id, self.mg_internal_origin_address),
                    (20, 'unload', receiving_wh.partner_id, self.mg_internal_destination_address),
                )
            ])
        return {'type': 'ir.actions.act_window', 'name': _('Internal address plan'),
                'res_model': 'mg.road.dispatch.plan', 'res_id': plan.id, 'view_mode': 'form'}


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    mg_internal_trip_order_id = fields.Many2one(related='mg_dispatch_plan_id.mg_internal_order_id',
                                               readonly=True, store=True, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_mg_internal_trip_order_id' in self.env.context or any(
            'mg_internal_trip_order_id' in vals for vals in vals_list
        ):
            raise AccessError(_('The internal trip source is derived from the plan.'))
        return super().create(vals_list)

    def write(self, vals):
        if 'mg_internal_trip_order_id' in vals:
            raise AccessError(_('The internal trip source is derived from the plan.'))
        return super().write(vals)
