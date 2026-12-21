from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools.float_utils import float_compare


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    def _mg_independent_review_snapshot(self, *, assigned=False):
        self.ensure_one()
        self._mg_precheck_scope(assigned=assigned)
        plan = self.mg_dispatch_plan_id
        order = plan.mg_internal_order_id
        if not order:
            raise ValidationError(_('Review only a same-company internal transport draft.'))
        plan.lock_for_update(allow_referencing=True)
        plan.invalidate_recordset()
        # The established precheck locks and revalidates the original loading transfer.
        issues = self._mg_fleet_findings(assigned=assigned)
        if issues:
            raise ValidationError(_('Resolve readiness issues before review: %s') % '\n'.join(issues.values()))
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        loads = self.load_ids
        stops = plan.stop_ids.sorted(lambda stop: (stop.sequence, stop.id))
        if (not loads or loads.order_line_id != order.line_ids or len(loads) != len(order.line_ids)
                or len(loads.mg_loading_move_line_id) != len(loads) or len(stops) != 2):
            raise ValidationError(_('Import every original loading line before review.'))
        loads._mg_check_internal_loading()
        assets = self.vehicle_id | self.trailer_id
        # Only read protected evidence identifiers in this already-authorized trip/company.
        evidence = self.env['mg.address.package.volume'].sudo().search([
            ('trip_id', '=', self.id), ('company_id', '=', self.company_id.id), ('state', '=', 'verified')
        ], order='id')
        evidence.lock_for_update(allow_referencing=True)
        volume = self._mg_volume_evidence()
        if volume is None:
            raise ValidationError(_('Complete independent verification of the full cargo volume before review.'))
        if any(float_compare(volume, asset.mg_max_volume_m3, precision_digits=6) > 0 for asset in assets):
            raise ValidationError(_('Verified cargo volume exceeds a recorded capacity.'))
        if any(not isfinite(asset.mg_max_weight_kg) or asset.mg_max_weight_kg <= 0 for asset in assets):
            raise ValidationError(_('Record finite positive truck and trailer payload limits.'))
        driver = self.driver_id
        dt = fields.Datetime.to_string
        date = fields.Date.to_string
        return {
            'plan': plan.id, 'loading': order.mg_internal_loading_id.id, 'receiving': order.mg_internal_receiving_id.id,
            'schedule': [dt(self.planned_start), dt(self.planned_end)],
            'route': [dt(plan.routed_at), plan.distance_km, plan.duration_minutes, plan.route_geometry],
            'stops': [[s.id, s.sequence, s.kind, s.partner_id.id, s.address] for s in stops],
            'weight_kg': plan.payload_kg, 'volume_m3': volume, 'volume_records': evidence.ids,
            'cargo': [[l.id, l.mg_loading_move_line_id.id, l.order_line_id.id, l.mg_loading_product_id.id,
                       l.mg_loading_uom_id.id, l.quantity, l.mg_loading_move_line_id.lot_id.id,
                       l.mg_loading_move_line_id.result_package_id.id, l.mg_loading_move_line_id.owner_id.id,
                       l.mg_loading_plan_stop_id.id, l.mg_receiving_plan_stop_id.id] for l in loads.sorted('id')],
            'assets': [[a.id, a.company_id.id, a.active, a.mg_readiness, date(a.mg_permit_expiry),
                        a.mg_max_weight_kg, a.mg_max_volume_m3] for a in assets.sorted('id')],
            'truck': self.vehicle_id.id, 'trailer': self.trailer_id.id,
            'driver': [driver.id, driver.company_id.id, driver.active, driver.available,
                       date(driver.license_expiry), sorted(driver.license_category_ids.ids), dt(driver.write_date)],
            'license_category': self.company_id.sudo().mg_address_license_category_id.id,
        }

    def action_mg_internal_review_history(self):
        self._mg_precheck_scope()
        if not self.mg_internal_trip_order_id:
            raise ValidationError(_('Review only a same-company internal transport draft.'))
        return {'type': 'ir.actions.act_window', 'name': _('Readiness review history'),
                'res_model': 'mg.internal.dispatch.review', 'view_mode': 'list,form',
                'domain': [('trip_id', '=', self.id)]}

    def action_mg_open_internal_review(self):
        self.ensure_one()
        self._mg_precheck_scope()
        if not self.mg_internal_trip_order_id:
            raise ValidationError(_('Review only a same-company internal transport draft.'))
        review = self.env['mg.internal.dispatch.review']._mg_request(self)
        return {'type': 'ir.actions.act_window', 'name': _('Independent readiness review'),
                'res_model': review._name, 'res_id': review.id, 'view_mode': 'form', 'target': 'current'}


class Review(models.Model):
    _name = 'mg.internal.dispatch.review'
    _description = 'Independent Internal Dispatch Readiness Review'
    _check_company_auto = True

    trip_id = fields.Many2one('mg.transport.trip', required=True, readonly=True,
                              check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='trip_id.company_id', store=True)
    state = fields.Selection([('pending', 'Pending review'), ('reviewed', 'Reviewed, not assigned'),
                              ('retired', 'Retired')], default='pending', required=True, readonly=True)
    snapshot = fields.Json(required=True, readonly=True)
    evidence_summary = fields.Text(string='Captured readiness evidence', compute='_compute_evidence_summary')
    reviewed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    reviewed_at = fields.Datetime(readonly=True)
    retired_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    retired_at = fields.Datetime(readonly=True)
    slot = fields.Integer(readonly=True)
    _one_current = models.Constraint('UNIQUE(trip_id, slot)', 'Only one current review is allowed per trip.')

    @api.depends('snapshot')
    @api.depends_context('lang')
    def _compute_evidence_summary(self):
        for review in self:
            s = review.snapshot or {}
            assets = '\n'.join(
                self.env._('Asset no. %(asset)s: capacity %(weight)s kg / %(volume)s m³; permit until %(date)s',
                  asset=a[0], weight=a[5], volume=a[6], date=a[4]) for a in s.get('assets', []))
            itinerary = '\n'.join(stop[4] for stop in s.get('stops', []))
            if not s:
                review.evidence_summary = False
                continue
            review.evidence_summary = '\n'.join((
                self.env._('Cargo: %(weight)s kg / %(volume)s m³ across %(lines)s loading lines',
                  weight=s['weight_kg'], volume=s['volume_m3'], lines=len(s['cargo'])),
                self.env._('Measured route: %(distance)s km; measured at %(at)s UTC',
                  distance=s['route'][1], at=s['route'][0]),
                itinerary,
                self.env._('Trip window: %(start)s to %(end)s UTC', start=s['schedule'][0], end=s['schedule'][1]),
                assets,
                self.env._('Driver no. %(driver)s: license valid until %(expiry)s (required category no. %(category)s)',
                  driver=s['driver'][0], expiry=s['driver'][4], category=s['license_category']),
                self.env._('Reviewed measurements: %s') % ', '.join(map(str, s['volume_records'])),
            ))

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Start a readiness review from the internal trip.'))

    def write(self, vals):
        raise AccessError(_('Readiness review evidence is read-only.'))

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise AccessError(_('Keep readiness review history.'))

    @api.model
    def _mg_request(self, trip):
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('Transport management access is required.'))
        trip._mg_precheck_scope()
        if not trip.mg_internal_trip_order_id:
            raise ValidationError(_('Review only a same-company internal transport draft.'))
        trip.mg_dispatch_plan_id.lock_for_update(allow_referencing=True)
        current = self.search([('trip_id', '=', trip.id), ('slot', '=', 1)], limit=1)
        if current:
            return current
        snapshot = trip._mg_independent_review_snapshot()
        clean = {key: val for key, val in self.env.context.items() if not key.startswith('default_')}
        return super(Review, self.with_context(clean)).create(
            {'trip_id': trip.id, 'state': 'pending', 'slot': 1, 'snapshot': snapshot})

    def _mg_reviewer(self):
        self.ensure_one()
        self.check_access('write')
        if (not self.env.user.has_group('mg_internal_dispatch_review.group_dispatch_reviewer')
                or self.create_uid == self.env.user):
            raise AccessError(_('A different authorized reviewer is required.'))
        self.trip_id._mg_precheck_scope()
        self.trip_id.mg_dispatch_plan_id.lock_for_update(allow_referencing=True)
        self.lock_for_update()
        self.invalidate_recordset()

    def _mg_require_current_review(self):
        self.ensure_one()
        self.check_access('read')
        if self.state != 'reviewed' or self.slot != 1:
            raise ValidationError(_('An active completed independent review is required.'))
        if self.trip_id._mg_independent_review_snapshot() != self.snapshot:
            raise ValidationError(_('Readiness evidence changed; retire this review and request a new one.'))

    def action_check_current(self):
        self._mg_require_current_review()
        return {'type': 'ir.actions.client', 'tag': 'display_notification',
                'params': {'message': _('The review matches the current evidence. Assignment is not authorized.'),
                           'type': 'success'}}

    def action_review(self):
        self._mg_reviewer()
        if self.state != 'pending':
            raise ValidationError(_('Only pending requests can be reviewed.'))
        if self.trip_id._mg_independent_review_snapshot() != self.snapshot:
            raise ValidationError(_('Readiness evidence changed; retire this review and request a new one.'))
        return super().write({'state': 'reviewed', 'reviewed_by': self.env.uid, 'reviewed_at': fields.Datetime.now()})

    def action_retire(self):
        self._mg_reviewer()
        if self.state == 'retired':
            raise ValidationError(_('This review was already retired.'))
        return self._mg_retire_evidence(self.env.uid)

    @api.private
    def _mg_retire_evidence(self, actor_id):
        self.ensure_one()
        return super().write({'state': 'retired', 'slot': -self.id,
                              'retired_by': actor_id, 'retired_at': fields.Datetime.now()})
