from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Custody(models.Model):
    _inherit = 'mg.internal.loading.custody'

    def action_mg_route_suitability(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('Local truck route assessment'),
                'res_model': 'mg.internal.route.suitability', 'view_mode': 'list,form',
                'domain': [('custody_id', '=', self.id)], 'context': {'default_custody_id': self.id}}


class Suitability(models.Model):
    _name = 'mg.internal.route.suitability'
    _description = 'Local Truck Route Assessment'
    _rec_name = 'reference'
    _check_company_auto = True

    custody_id = fields.Many2one('mg.internal.loading.custody', required=True, readonly=True,
                                  check_company=True, ondelete='restrict')
    company_id = fields.Many2one(related='custody_id.company_id', store=True, index=True)
    trip_id = fields.Many2one(related='custody_id.trip_id')
    review_id = fields.Many2one(related='custody_id.review_id')
    snapshot = fields.Json(readonly=True, required=True)
    distance_km = fields.Float(compute='_compute_planning_distance')
    reference = fields.Char(required=True, string='Local assessment reference')
    authority = fields.Char(required=True, string='Local evidence issuer')
    assessor_notes = fields.Text(required=True, string='Checked route restrictions and sources')
    evidence_class = fields.Selection([('field', 'Operational field evidence'), ('synthetic', 'Synthetic test evidence')],
                                       required=True)
    warnings = fields.Selection([('none', 'No unresolved warnings'), ('resolved', 'Warnings resolved'),
                                 ('unresolved', 'Unresolved warnings')], required=True)
    resolution = fields.Text()
    gross_kg = fields.Float(required=True, digits=(16, 3), string='Measured gross combination weight (kg)')
    height_m = fields.Float(required=True, digits=(9, 3), string='Overall height (m)')
    width_m = fields.Float(required=True, digits=(9, 3), string='Overall width (m)')
    length_m = fields.Float(required=True, digits=(9, 3), string='Overall length (m)')
    axle_count = fields.Integer(required=True, string='Measured combination axles')
    axle_reference = fields.Char(required=True, string='Axle weight evidence reference')
    weighing_reference = fields.Char(required=True, string='Gross weight evidence reference')
    assessed_at = fields.Datetime(required=True)
    valid_until = fields.Datetime(required=True)
    state = fields.Selection([('recorded', 'Recorded'), ('verified', 'Reviewed local evidence'),
                              ('retired', 'Superseded')], required=True, readonly=True)
    checked_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    checked_at = fields.Datetime(readonly=True)
    retired_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    retired_at = fields.Datetime(readonly=True)
    slot = fields.Integer(required=True, readonly=True)
    _one_current = models.Constraint('UNIQUE(custody_id, slot)', 'Only one current route assessment per custody record.')

    @api.depends('snapshot')
    def _compute_planning_distance(self):
        for rec in self:
            rec.distance_km = (rec.snapshot or {}).get('custody', {}).get('route', [None, 0])[1]

    @api.model
    @api.private
    def _mg_evidence_snapshot(self, custody):
        custody.check_access('read')
        if custody.state != 'verified':
            raise ValidationError(_('Complete independent custody verification first.'))
        snap = custody._mg_current_snapshot()
        assets = custody.trip_id.vehicle_id | custody.trip_id.trailer_id
        return {'custody': snap, 'checked_at': fields.Datetime.to_string(custody.checked_at),
                'checked_by': custody.checked_by.id,
                'axles': [[asset.id, asset.mg_axle_count] for asset in assets.sorted('id')]}

    @api.model_create_multi
    def create(self, values_list):
        allowed = {'custody_id', 'reference', 'authority', 'assessor_notes', 'evidence_class', 'warnings',
                   'resolution', 'gross_kg', 'height_m', 'width_m', 'length_m', 'axle_count',
                   'axle_reference', 'weighing_reference', 'assessed_at', 'valid_until'}
        if len(values_list) != 1 or set(values_list[0]) - allowed:
            raise AccessError(_('Record one route assessment; decision fields are protected.'))
        values = dict(values_list[0])
        custody = self.env['mg.internal.loading.custody'].browse(
            values.get('custody_id') or self.env.context.get('default_custody_id')).exists()
        if not custody:
            raise ValidationError(_('Select a verified custody record.'))
        snapshot = self._mg_evidence_snapshot(custody)
        if self.search_count([('custody_id', '=', custody.id), ('slot', '=', 1)], limit=1):
            raise ValidationError(_('Supersede the previous route assessment before recording a replacement.'))
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        rec = super(Suitability, self.with_context(clean)).create(dict(
            values, custody_id=custody.id, slot=1, state='recorded', snapshot=snapshot))
        rec._mg_validate_evidence()
        return rec

    def write(self, values):
        raise AccessError(_('Recorded route evidence is immutable.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_assessments(self):
        raise AccessError(_('Keep the original route assessment.'))

    def _mg_validate_evidence(self):
        self.ensure_one()
        vehicle_axles = [a[1] for a in self.snapshot['axles']]
        nums = (self.gross_kg, self.height_m, self.width_m, self.length_m)
        if (not all(isfinite(n) and n > 0 for n in nums)
                or self.gross_kg <= self.snapshot['custody']['weight_kg']
                or not vehicle_axles or min(vehicle_axles) <= 0 or self.axle_count != sum(vehicle_axles)):
            raise ValidationError(_('Record matching axles, measured dimensions and gross weight including the vehicle.'))
        if any(not (v or '').strip() for v in (
                self.reference, self.authority, self.assessor_notes, self.axle_reference, self.weighing_reference)):
            raise ValidationError(_('Record the local assessment, weighbridge and axle evidence references.'))
        now = fields.Datetime.now()
        if (not self.assessed_at or not self.valid_until or self.assessed_at < self.custody_id.observed_at
                or self.assessed_at > now or self.valid_until <= now or self.valid_until < self.trip_id.planned_end):
            raise ValidationError(_('The assessment must be current and cover the entire planned trip window.'))

    @api.private
    def _mg_current_local_evidence(self):
        self.ensure_one()
        self.check_access('read')
        snapshot = self._mg_evidence_snapshot(self.custody_id)
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        if self.slot != 1 or self.state == 'retired' or snapshot != self.snapshot:
            raise ValidationError(_('This route assessment no longer applies to the current assignment.'))
        self._mg_validate_evidence()
        if self.warnings == 'unresolved' or (self.warnings == 'resolved' and not (self.resolution or '').strip()):
            raise ValidationError(_('Resolve and document route warnings before verification.'))
        return snapshot

    @api.private
    def _mg_require_operational_evidence(self):
        self._mg_current_local_evidence()
        if self.state != 'verified' or self.evidence_class != 'field':
            raise ValidationError(_('A verified operational field assessment is required.'))
        # The existing planning source does not version live vs synthetic route provenance.
        # A physical assessment cannot silently promote this planning measurement.
        raise ValidationError(_('Live road measurement provenance is not yet verified.'))

    def _mg_authorize_decision(self):
        self.ensure_one()
        self.check_access('write')
        if (not self.env.user.has_group('mg_internal_route_suitability.group_local_route_reviewer')
                or self.env.user == self.create_uid):
            raise AccessError(_('A different authorized local route reviewer is required.'))

    def action_verify(self):
        self._mg_authorize_decision()
        self._mg_current_local_evidence()
        if self.state == 'verified':
            return True
        return super().write({'state': 'verified', 'checked_by': self.env.uid, 'checked_at': fields.Datetime.now()})

    def action_retire(self):
        self._mg_authorize_decision()
        # Retiring stale evidence does not require the previous assignment to still be valid.
        self.custody_id.lock_for_update(allow_referencing=True)
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'retired':
            return True
        return super().write({'state': 'retired', 'slot': -self.id, 'retired_by': self.env.uid,
                              'retired_at': fields.Datetime.now()})
