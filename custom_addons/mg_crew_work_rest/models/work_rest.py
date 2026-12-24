from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


CONTROLLED = frozenset({
    'state', 'duration_hours', 'voided_by_id', 'voided_at',
    'create_uid', 'create_date', 'write_uid', 'write_date',
})


class WorkRestInterval(models.Model):
    _name = 'mg.crew.work.rest'
    _description = 'Crew Work and Rest Interval'
    _inherit = 'mg.company.mixin'
    _rec_name = 'start_at'
    _order = 'start_at desc, id desc'

    employee_id = fields.Many2one('hr.employee', string='Seafarer', required=True,
                                  index=True, check_company=True, ondelete='restrict')
    kind = fields.Selection([('work', 'Work'), ('rest', 'Rest')], string='Interval type', required=True)
    start_at = fields.Datetime(string='Start time', required=True, index=True)
    end_at = fields.Datetime(string='End time', required=True)
    duration_hours = fields.Float(string='Recorded hours', compute='_compute_duration', store=True)
    state = fields.Selection([('recorded', 'Recorded'), ('void', 'Voided')],
                             string='State', default='recorded', required=True, readonly=True, index=True)
    voided_by_id = fields.Many2one('res.users', string='Voided by', readonly=True, copy=False)
    voided_at = fields.Datetime(string='Voided at', readonly=True, copy=False)

    _positive_interval = models.Constraint(
        'CHECK(start_at < end_at)',
        'End time must be later than start time.',
    )
    # Singleton integer ranges compare employee IDs without requiring btree_gist.
    # Half-open time intervals allow an end instant to be the next start instant.
    # PostgreSQL enforces this across concurrent sessions, including imports.
    _no_recorded_overlap = models.Constraint(
        "EXCLUDE USING gist (int8range(employee_id::bigint, employee_id::bigint + 1, '[)') WITH &&, "
        "(CASE WHEN start_at < end_at THEN tsrange(start_at, end_at, '[)') ELSE 'empty'::tsrange END) WITH &&) "
        "WHERE (state = 'recorded')",
        'Recorded work and rest intervals for the same seafarer cannot overlap.',
    )

    @api.depends('start_at', 'end_at')
    def _compute_duration(self):
        for row in self:
            row.duration_hours = ((row.end_at - row.start_at).total_seconds() / 3600
                                  if row.start_at and row.end_at else 0.0)

    @api.model_create_multi
    def create(self, vals_list):
        if any('default_' + key in self.env.context for key in CONTROLLED):
            raise AccessError(_('Recorded interval control fields cannot be supplied.'))
        if any(CONTROLLED.intersection(values) for values in vals_list):
            raise AccessError(_('Recorded interval control fields cannot be supplied.'))
        defaults = self.default_get(['employee_id', 'company_id', 'start_at', 'end_at'])
        allowed_companies = self.env.companies.ids
        prepared = []
        for values in vals_list:
            values = {**defaults, **values}
            employee = self.env['hr.employee'].browse(values.get('employee_id'))
            if not employee or values.get('company_id') not in allowed_companies:
                raise AccessError(_('Choose an employee from an enabled company.'))
            employee.check_access('read')
            if employee.company_id.id != values['company_id']:
                raise AccessError(_('Choose an employee from an enabled company.'))
            start = fields.Datetime.to_datetime(values.get('start_at'))
            finish = fields.Datetime.to_datetime(values.get('end_at'))
            if not start or not finish or start >= finish:
                raise ValidationError(_('End time must be later than start time.'))
            prepared.append(dict(values, state='recorded'))
        rows = super().create(prepared)
        rows._log_event('crew_work_rest_recorded')
        return rows

    def write(self, values):
        if values:
            raise AccessError(_('Recorded intervals are immutable. Void an incorrect entry and enter its replacement.'))
        return super().write(values)

    def action_void_for_correction(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_crew_work_rest.group_work_rest_supervisor'):
            raise AccessError(_('Only an authorized work and rest supervisor may void an entry.'))
        self.lock_for_update()
        if self.state != 'recorded':
            raise ValidationError(_('Only a recorded interval can be voided.'))
        self.employee_id.check_access('read')
        super().write({'state': 'void', 'voided_by_id': self.env.uid, 'voided_at': fields.Datetime.now()})
        self._log_event('crew_work_rest_voided')

    @api.ondelete(at_uninstall=False)
    def _keep_interval_history(self):
        raise AccessError(_('Work and rest entries are retained and cannot be deleted.'))
