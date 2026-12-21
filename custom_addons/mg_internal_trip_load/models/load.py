from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    def action_mg_import_internal_loads(self):
        self.ensure_one()
        self.check_access('write')
        if not self.mg_internal_trip_order_id or self.state != 'draft':
            raise ValidationError(_('Import cargo only on a draft from an internal warehouse transfer.'))
        plan = self.mg_dispatch_plan_id
        plan._mg_trip_draft_scope()
        # Keep the established order: plan -> source picking -> trip -> cargo lines.
        plan.lock_for_update(allow_referencing=True)
        plan.invalidate_recordset()
        plan._mg_validate_for_native_draft()
        self.lock_for_update()
        self.invalidate_recordset()
        order = plan.mg_internal_order_id
        lines = order.line_ids.sorted('id')
        lines.check_access('read')
        lines.lock_for_update()
        if not lines or len(lines.mg_internal_move_line_id) != len(lines):
            raise ValidationError(_('Every internal cargo line must map to a distinct loading line.'))
        stops = plan.stop_ids.sorted(lambda stop: (stop.sequence, stop.id))
        if (len(stops) != 2 or stops.mapped('kind') != ['load', 'unload']
                or stops[0].sequence >= stops[1].sequence or any(stop.order_ids != order for stop in stops)):
            raise ValidationError(_('The itinerary must contain the original loading and receiving stops.'))
        Load = self.env['mg.transport.load']
        # Cross-trip/cross-company checks disclose no allocations. Access to the source lines and
        # company has already been verified; the real create runs as the invoking operator.
        all_allocations = Load.sudo().search([('order_line_id', 'in', lines.ids)])
        existing = self.load_ids
        if all_allocations.ids and (set(all_allocations.ids) != set(existing.ids)
                or len(existing) != len(lines) or existing.order_line_id != lines):
            raise ValidationError(_('The loading lines already have inconsistent or other-trip allocations.'))
        if existing:
            if len(existing) != len(lines) or existing.order_line_id != lines:
                raise ValidationError(_('The existing cargo allocation does not cover the loading source.'))
            existing._mg_check_internal_loading()
        else:
            Load._mg_create_internal_loads([
                {'trip_id': self.id, 'order_line_id': line.id, 'quantity': line.mg_internal_move_line_id.quantity,
                 'mg_loading_move_line_id': line.mg_internal_move_line_id.id,
                 'mg_loading_plan_stop_id': stops[0].id, 'mg_receiving_plan_stop_id': stops[1].id}
                for line in lines
            ])
        return self.mg_dispatch_plan_id._mg_open_trip_draft(self)


class Load(models.Model):
    _inherit = 'mg.transport.load'

    mg_loading_move_line_id = fields.Many2one('stock.move.line', string='Original loading line',
        readonly=True, copy=False, check_company=True, index=True, ondelete='restrict')
    mg_loading_plan_stop_id = fields.Many2one('mg.road.dispatch.stop', string='Loading stop',
        readonly=True, copy=False, check_company=True, ondelete='restrict')
    mg_receiving_plan_stop_id = fields.Many2one('mg.road.dispatch.stop', string='Receiving stop',
        readonly=True, copy=False, check_company=True, ondelete='restrict')
    mg_loading_uom_id = fields.Many2one(related='order_line_id.uom_id', readonly=True, string='Loading unit')
    mg_loading_product_id = fields.Many2one(related='order_line_id.product_id', readonly=True, string='Loaded product')

    _one_stock_load = models.Constraint('UNIQUE(mg_loading_move_line_id)',
                                       'A stock loading line can only be allocated once.')

    @api.constrains('trip_id')
    def _mg_require_legacy_trip(self):
        # Address loads are allowed only with a real internal source, checked again below.
        return super(Load, self.filtered(lambda load: not load.mg_loading_move_line_id))._mg_require_legacy_trip()

    @api.constrains('trip_id', 'order_line_id', 'quantity', 'mg_loading_move_line_id',
                    'mg_loading_plan_stop_id', 'mg_receiving_plan_stop_id')
    def _mg_check_internal_loading(self):
        for load in self:
            line, source = load.order_line_id, load.mg_loading_move_line_id
            if not source:
                if line.order_id.mg_internal_loading_id:
                    raise ValidationError(_('Internal cargo can only be allocated from its native trip draft.'))
                continue
            plan = load.trip_id.mg_dispatch_plan_id
            order = plan.mg_internal_order_id
            start, end = load.mg_loading_plan_stop_id, load.mg_receiving_plan_stop_id
            if (not order or line.order_id != order or load.company_id != order.company_id
                    or source != line.mg_internal_move_line_id or source.state != 'done'
                    or source.picking_id != order.mg_internal_loading_id
                    or source.company_id != order.company_id or source.product_id != line.product_id
                    or source.product_uom_id != line.uom_id or source.quantity != load.quantity
                    or source.quantity != line.quantity or not start or not end
                    or start.plan_id != plan or end.plan_id != plan
                    or start.kind != 'load' or end.kind != 'unload' or start.sequence >= end.sequence
                    or start.order_ids != order or end.order_ids != order):
                raise ValidationError(_('The cargo allocation must match the native loading line and its two stops.'))

    @api.model
    def _mg_owned_fields(self):
        return {'mg_loading_move_line_id', 'mg_loading_plan_stop_id', 'mg_receiving_plan_stop_id',
                'mg_loading_uom_id', 'mg_loading_product_id'}

    @api.model_create_multi
    def create(self, vals_list):
        if any(self._mg_owned_fields() & vals.keys() for vals in vals_list) or any(
                f'default_{name}' in self.env.context for name in self._mg_owned_fields()):
            raise AccessError(_('Use the internal trip action to import cargo from stock.'))
        return super().create(vals_list)

    @api.model
    def _mg_create_internal_loads(self, vals_list):
        clean = {key: value for key, value in self.env.context.items() if not key.startswith('default_')}
        return super(Load, self.with_context(clean)).create(vals_list)

    def write(self, vals):
        if self._mg_owned_fields() & vals.keys() or (vals and self.mg_loading_move_line_id):
            raise AccessError(_('Imported loading allocations are read-only.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _mg_keep_imported_loads(self):
        if self.mg_loading_move_line_id:
            raise AccessError(_('Keep the imported allocations with their source trip.'))
