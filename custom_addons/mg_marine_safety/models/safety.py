from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class SafetyEvent(models.Model):
    _name = 'mg.marine.safety.event'
    _description = 'Maritime Safety Event'
    _inherit = 'mg.company.mixin'
    _order = 'occurred_at desc, id desc'

    name = fields.Char(string='Event summary', required=True)
    vessel_id = fields.Many2one('mg.vessel', required=True, index=True, ondelete='restrict', check_company=True)
    occurred_at = fields.Datetime(string='Occurrence time', required=True, index=True)
    event_kind = fields.Selection([
        ('near_miss', 'Near miss'), ('incident', 'Incident'),
    ], string='Event type', required=True)
    observation = fields.Text(string='Operational observation', required=True)
    state = fields.Selection([
        ('reported', 'Reported'), ('acknowledged', 'Acknowledged'),
    ], default='reported', required=True, readonly=True, index=True)
    acknowledged_by_id = fields.Many2one('res.users', string='Acknowledged by', readonly=True, ondelete='restrict')
    acknowledged_at = fields.Datetime(readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {'name', 'company_id', 'vessel_id', 'occurred_at', 'event_kind', 'observation'}
        controlled = {'id', 'state', 'acknowledged_by_id', 'acknowledged_at',
                      'create_uid', 'create_date', 'write_uid', 'write_date'}
        if any(f'default_{key}' in self.env.context for key in controlled):
            raise AccessError(_('Safety event control fields cannot be supplied.'))
        if any(values.keys() - allowed for values in vals_list):
            raise AccessError(_('Safety event control fields cannot be supplied.'))
        defaults = self.default_get(sorted(allowed))
        prepared = []
        for values in vals_list:
            values = {**defaults, **values}
            vessel = self.env['mg.vessel'].browse(values.get('vessel_id'))
            if not vessel or values.get('company_id') not in self.env.companies.ids:
                raise AccessError(_('Select an accessible vessel in the event company.'))
            vessel.check_access('read')
            if vessel.company_id.id != values['company_id']:
                raise AccessError(_('Select an accessible vessel in the event company.'))
            occurred_at = fields.Datetime.to_datetime(values.get('occurred_at'))
            if not occurred_at or occurred_at > fields.Datetime.now():
                raise ValidationError(_('Enter an occurrence time that is not in the future.'))
            if not all(isinstance(values.get(key), str) and values[key].strip() for key in ('name', 'observation')):
                raise ValidationError(_('Enter an event summary and an operational observation.'))
            prepared.append(dict(values, state='reported'))
        rows = super().create(prepared)
        rows._log_event('marine_safety_event_reported')
        return rows

    def write(self, vals):
        if vals:
            raise AccessError(_('Filed safety events cannot be edited.'))
        return super().write(vals)

    def action_acknowledge(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_marine_safety.group_safety_reviewer'):
            raise AccessError(_('Only a safety reviewer may acknowledge a report.'))
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        self.vessel_id.check_access('read')
        if self.create_uid == self.env.user:
            raise AccessError(_('You cannot acknowledge your own safety report.'))
        if self.state == 'acknowledged':
            return True
        super().write({'state': 'acknowledged', 'acknowledged_by_id': self.env.uid,
                       'acknowledged_at': fields.Datetime.now()})
        self._log_event('marine_safety_event_acknowledged')
        return True

    @api.ondelete(at_uninstall=False)
    def _protect_event_history(self):
        raise AccessError(_('Filed safety events cannot be deleted.'))
