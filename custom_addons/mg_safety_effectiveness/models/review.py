from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class EffectivenessReview(models.Model):
    _name = 'mg.safety.effectiveness.review'
    _description = 'Corrective Action Effectiveness Review'
    _inherit = 'mg.safety.filed.record'
    _order = 'observed_at desc, id desc'
    _rec_name = 'evidence_ref'

    action_id = fields.Many2one('mg.safety.corrective.action', string='Verified corrective action',
                                required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one(related='action_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='action_id.vessel_id', store=True, index=True)
    observed_at = fields.Datetime(string='Observation time', required=True)
    evidence_ref = fields.Char(string='Observation reference', required=True)
    outcome = fields.Selection([
        ('effective', 'Effective'), ('ineffective', 'Ineffective'), ('inconclusive', 'Inconclusive'),
    ], string='Observed outcome', required=True)
    observation = fields.Text(string='Operational observation', required=True)

    _unique_observation = models.Constraint(
        'UNIQUE(action_id, evidence_ref)',
        'This observation reference is already used for the corrective action.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group('mg_safety_effectiveness.group_effectiveness_reviewer'):
            raise AccessError(_('Only a designated effectiveness reviewer may file an observation.'))
        rows = self._prepare_submission(vals_list, {
            'action_id', 'observed_at', 'evidence_ref', 'outcome', 'observation',
        })
        for vals in rows:
            self._required_text(vals, ('evidence_ref', 'observation'))
            action = self.env['mg.safety.corrective.action'].browse(vals.get('action_id'))
            if not action:
                raise ValidationError(_('Select a verified corrective action.'))
            action.check_access('read')
            case = action.investigation_id
            case.check_access('read')
            event = case.event_id
            event.check_access('read')
            if not (action.verified_at and action.verified_by_id):
                raise ValidationError(_('The implementation must be verified before reviewing effectiveness.'))
            participants = event.create_uid | case.create_uid | action.create_uid | action.verified_by_id
            if self.env.user in participants:
                raise AccessError(_('The effectiveness reviewer must be independent of the report, investigation, action and implementation verification.'))
            observed = fields.Datetime.to_datetime(vals.get('observed_at'))
            if not observed or not action.verified_at <= observed <= fields.Datetime.now():
                raise ValidationError(_('Observation time must be between implementation verification and the current time.'))
            vals['evidence_ref'] = vals['evidence_ref'].strip()
        return super().create(rows)
