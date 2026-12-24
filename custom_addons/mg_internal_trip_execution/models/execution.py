from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    # Existing address-trip create/write guards protect all transit fields.
    mg_departure_assessment_id = fields.Many2one(
        'mg.internal.route.suitability', readonly=True, copy=False,
        check_company=True, ondelete='restrict', string='Departure route assessment')
    mg_destination_match_id = fields.Many2one(
        'mg.internal.receipt.match', readonly=True, copy=False,
        check_company=True, ondelete='restrict', string='Confirmed destination match')

    @api.model_create_multi
    def create(self, vals_list):
        names = {'mg_departure_assessment_id', 'mg_destination_match_id'}
        if any(names & vals.keys() for vals in vals_list) or any(
                f'default_{name}' in self.env.context for name in names):
            raise AccessError(_('Trip execution evidence is controlled by the workflow.'))
        return super().create(vals_list)

    def write(self, vals):
        if {'mg_departure_assessment_id', 'mg_destination_match_id'} & vals.keys():
            raise AccessError(_('Trip execution evidence is controlled by the workflow.'))
        return super().write(vals)

    def action_start(self):
        if not self.filtered('mg_internal_trip_order_id'):
            return super().action_start()
        self.ensure_one()
        self.check_access('write')
        plan = self.mg_dispatch_plan_id
        plan._mg_trip_draft_scope()
        order = self.mg_internal_trip_order_id
        plan.lock_for_update(allow_referencing=True)
        order.mg_internal_loading_id.lock_for_update(allow_referencing=True)
        order.mg_internal_receiving_id.lock_for_update(allow_referencing=True)
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'in_progress' and self.actual_start and self.mg_departure_assessment_id:
            return True
        self._mg_live_assigned_custody_snapshot()
        assessment = self.env['mg.internal.route.suitability'].search([
            ('trip_id', '=', self.id), ('company_id', '=', self.company_id.id),
            ('custody_id.review_id', '=', self.mg_internal_assignment_review_id.id),
            ('slot', '=', 1), ('state', '=', 'verified'),
        ], limit=1)
        if not assessment:
            raise ValidationError(_('Departure requires current, independently reviewed route evidence.'))
        # This fails closed until an operational provider observation is verified.
        # A caller-provided context flag cannot replace this private evidence check.
        assessment._mg_require_operational_evidence()
        now = fields.Datetime.now()
        if not self.planned_start <= now < self.planned_end:
            raise ValidationError(_('Departure must occur within the approved assignment window.'))
        assets = self._mg_lock_trip_resources()
        if self.sudo().search_count([
            ('company_id', '=', self.company_id.id), ('id', '!=', self.id), ('state', '=', 'in_progress'),
            '|', '|', ('vehicle_id', 'in', assets.ids), ('trailer_id', 'in', assets.ids),
            ('driver_id', '=', self.driver_id.id),
        ], limit=1):
            raise ValidationError(_('A selected resource is already in transit.'))
        self._mg_advance_trip_resource_revisions(assets)
        return self._mg_apply_trip_transition('in_progress', {
            'actual_start': now, 'mg_departure_assessment_id': assessment.id,
        })

    def action_delivered(self):
        if not self.filtered('mg_internal_trip_order_id'):
            return super().action_delivered()
        self.ensure_one()
        self.check_access('write')
        plan = self.mg_dispatch_plan_id
        plan._mg_trip_draft_scope()
        plan.lock_for_update(allow_referencing=True)
        order = self.mg_internal_trip_order_id
        snapshot = order._mg_internal_receipt_snapshot()
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'delivered' and self.mg_destination_match_id:
            return True
        if self.state != 'in_progress' or not self.actual_start or not self.mg_departure_assessment_id:
            raise ValidationError(_('A recorded internal departure is required before delivery.'))
        match = self.env['mg.internal.receipt.match'].search([('order_id', '=', order.id)], limit=1)
        match.lock_for_update(allow_referencing=True)
        match.invalidate_recordset()
        if snapshot['status'] != 'matched' or not match.confirmed_by or match.snapshot != snapshot:
            raise ValidationError(_('Delivery requires the independently confirmed match for the complete original receipt.'))
        receipts = self.env['stock.picking'].browse(sorted({row[0] for row in snapshot['receipts']}))
        if not receipts or any(not rec.date_done or rec.date_done < self.actual_start for rec in receipts):
            raise ValidationError(_('The linked warehouse receipts must follow the recorded departure.'))
        return self._mg_apply_trip_transition('delivered', {
            'actual_end': max(receipts.mapped('date_done')), 'mg_destination_match_id': match.id,
        })
