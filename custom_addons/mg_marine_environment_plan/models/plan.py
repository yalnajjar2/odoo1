from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class FrozenEnvironmentalPlan(models.AbstractModel):
    _name = 'mg.marine.environment.plan.frozen'
    _description = 'Retained environmental planning evidence'

    def _prepare_rows(self, batch, allowed):
        if not (self.env.user.has_group('mg_marine_environment_factor.group_filer')
                and self.env.user.has_group('mg_logistics_core.group_logistics_user')):
            raise AccessError(_('Environmental filing and maritime access are both required.'))
        if (any(vals.keys() - allowed for vals in batch)
                or any(k.startswith('default_') and k[8:] not in allowed for k in self.env.context)):
            raise AccessError(_('Do not supply internal measurement planning fields.'))
        defaults = self.default_get(sorted(allowed))
        return [{**defaults, **vals} for vals in batch]

    def _required_text(self, vals, key):
        value = vals.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValidationError(_('Complete the plan reference and purpose.'))
        return value.strip()

    def write(self, vals):
        if vals:
            raise AccessError(_('Filed measurement plans and links cannot be edited.'))
        return super().write(vals)

    def copy(self, default=None):
        raise AccessError(_('Filed measurement plans and links cannot be duplicated.'))

    @api.ondelete(at_uninstall=False)
    def _preserve_measurement_history(self):
        raise AccessError(_('Filed measurement plans and links cannot be deleted.'))


class EnvironmentalMeasurementPlan(models.Model):
    _name = 'mg.marine.environment.plan'
    _description = 'Environmental Measurement Plan'
    _inherit = 'mg.marine.environment.plan.frozen'
    _rec_name = 'code'
    _order = 'planned_on desc, id desc'

    vessel_id = fields.Many2one('mg.vessel', required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one(related='vessel_id.company_id', store=True, index=True)
    code = fields.Char(string='Plan reference', required=True, index=True)
    planned_on = fields.Date(string='Planned observation date', required=True)
    purpose = fields.Text(string='Observation purpose', required=True)
    observation_ids = fields.One2many('mg.marine.environment.observation.link', 'plan_id',
                                     string='Linked tank observations', readonly=True)
    _reference_unique = models.Constraint(
        'UNIQUE(company_id, vessel_id, code)', 'This plan reference already exists for the vessel and company.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        rows = self._prepare_rows(vals_list, {'vessel_id', 'code', 'planned_on', 'purpose'})
        for row in rows:
            vessel = self.env['mg.vessel'].browse(row.get('vessel_id')).exists()
            if not vessel:
                raise ValidationError(_('Select a vessel.'))
            vessel.check_access('read')
            row['code'] = self._required_text(row, 'code').upper()
            row['purpose'] = self._required_text(row, 'purpose')
        return super().create(rows)

    def action_link_observation(self):
        self.ensure_one()
        self.check_access('read')
        self.env['mg.marine.environment.observation.link'].check_access('create')
        return {
            'type': 'ir.actions.act_window',
            'name': _('Link a tank observation'),
            'res_model': 'mg.marine.environment.observation.link',
            'view_mode': 'form', 'target': 'current',
            'context': {'default_plan_id': self.id},
        }


class EnvironmentalObservationReference(models.Model):
    _name = 'mg.marine.environment.observation.link'
    _description = 'Measurement Plan Observation Reference'
    _inherit = 'mg.marine.environment.plan.frozen'
    _rec_name = 'reading_id'
    _order = 'id desc'

    plan_id = fields.Many2one('mg.marine.environment.plan', string='Measurement plan',
                              required=True, index=True, ondelete='restrict')
    reading_id = fields.Many2one('mg.bunker.reading', string='Original tank observation',
                                 required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one(related='plan_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='plan_id.vessel_id', store=True, index=True)
    _observation_unique = models.Constraint(
        'UNIQUE(plan_id, reading_id)', 'This original observation is already linked to the plan.',
    )

    def _check_sources(self, plan, reading):
        plan.check_access('read')
        reading.check_access('read')
        if reading.vessel_id != plan.vessel_id or reading.company_id != plan.company_id:
            raise ValidationError(_('The plan and tank observation must belong to the same vessel and company.'))

    @api.model_create_multi
    def create(self, vals_list):
        rows = self._prepare_rows(vals_list, {'plan_id', 'reading_id'})
        for row in rows:
            plan = self.env['mg.marine.environment.plan'].browse(row.get('plan_id')).exists()
            reading = self.env['mg.bunker.reading'].browse(row.get('reading_id')).exists()
            if not plan or not reading:
                raise ValidationError(_('Select a measurement plan and an original tank observation.'))
            self._check_sources(plan, reading)
        return super().create(rows)

    def action_open_observation(self):
        self.ensure_one()
        self.check_access('read')
        self._check_sources(self.plan_id, self.reading_id)
        return {
            'type': 'ir.actions.act_window',
            'name': _('Original tank observation'),
            'res_model': 'mg.bunker.reading', 'res_id': self.reading_id.id,
            'view_mode': 'form', 'target': 'current',
        }
