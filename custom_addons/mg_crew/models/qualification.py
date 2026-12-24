from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


WORKFLOW_FIELDS = frozenset({
    'state', 'draft_editor_id', 'reviewer_id', 'reviewed_at',
    'voided_by_id', 'voided_at', 'create_uid', 'create_date', 'write_uid', 'write_date',
})


class CrewQualification(models.Model):
    _name = 'mg.crew.qualification'
    _inherit = 'mg.company.mixin'
    _description = 'Maritime Crew Qualification'
    _order = 'valid_until, id'

    name = fields.Char(string='Qualification', required=True, size=120)
    employee_id = fields.Many2one('hr.employee', string='Seafarer', required=True,
                                  check_company=True, ondelete='restrict', index=True)
    issuer = fields.Char(string='Issuing body', required=True, size=120)
    evidence_ref = fields.Char(string='Professional evidence reference', required=True, size=96)
    valid_from = fields.Date(string='Valid from', required=True)
    valid_until = fields.Date(string='Valid through', required=True, index=True)
    state = fields.Selection(
        [('draft', 'Draft'), ('reviewed', 'Evidence reviewed'), ('void', 'Voided')],
        default='draft', required=True, readonly=True, index=True, copy=False,
    )
    validity = fields.Selection(
        [('future', 'Not yet effective'), ('current', 'Within stated dates'), ('expired', 'Expired')],
        compute='_compute_validity', compute_sudo=False, string='Recorded date status',
    )
    draft_editor_id = fields.Many2one('res.users', string='Last draft editor', readonly=True, copy=False)
    reviewer_id = fields.Many2one('res.users', string='Evidence reviewer', readonly=True, copy=False)
    reviewed_at = fields.Datetime(string='Reviewed at', readonly=True, copy=False)
    voided_by_id = fields.Many2one('res.users', string='Voided by', readonly=True, copy=False)
    voided_at = fields.Datetime(string='Voided at', readonly=True, copy=False)

    _unique_qualification = models.Constraint(
        'UNIQUE(company_id, employee_id, issuer, evidence_ref, valid_from)',
        'This professional evidence is already registered for the employee and start date.',
    )

    @api.depends('valid_from', 'valid_until')
    @api.depends_context('tz')
    def _compute_validity(self):
        for row in self:
            today = fields.Date.context_today(row)
            if not row.valid_from or not row.valid_until:
                row.validity = False
            elif today < row.valid_from:
                row.validity = 'future'
            else:
                row.validity = 'expired' if today > row.valid_until else 'current'

    @api.constrains('valid_from', 'valid_until', 'name', 'issuer', 'evidence_ref')
    def _check_evidence(self):
        for row in self:
            if row.valid_until and row.valid_from and row.valid_until < row.valid_from:
                raise ValidationError(_('The validity end must not precede the start.'))
            if not all((row[key] or '').strip() for key in ('name', 'issuer', 'evidence_ref')):
                raise ValidationError(_('Enter the qualification, issuer and professional evidence reference.'))

    @api.model
    def _normalize_evidence(self, values):
        return {
            key: value.strip() if key in ('name', 'issuer', 'evidence_ref') and isinstance(value, str) else value
            for key, value in values.items()
        }

    @api.model_create_multi
    def create(self, vals_list):
        if any('default_' + key in self.env.context for key in WORKFLOW_FIELDS):
            raise AccessError(_('Evidence workflow fields cannot be supplied.'))
        if any(WORKFLOW_FIELDS.intersection(values) for values in vals_list):
            raise AccessError(_('Evidence workflow fields cannot be supplied.'))
        defaults = self.default_get(['name', 'issuer', 'evidence_ref', 'employee_id', 'company_id'])
        prepared = []
        allowed_companies = self.env.companies.ids
        for values in vals_list:
            values = self._normalize_evidence({**defaults, **values})
            employee = self.env['hr.employee'].browse(values.get('employee_id'))
            if not employee or values.get('company_id') not in allowed_companies:
                raise AccessError(_('Choose an employee from an enabled company.'))
            employee.check_access('read')
            if employee.company_id.id != values['company_id']:
                raise AccessError(_('Choose an employee from an enabled company.'))
            prepared.append(dict(values, state='draft', draft_editor_id=self.env.uid))
        return super().create(prepared)

    def write(self, values):
        if WORKFLOW_FIELDS.intersection(values) or {'company_id', 'employee_id'}.intersection(values):
            raise AccessError(_('Evidence workflow, company and employee fields cannot be changed directly.'))
        if not values:
            return super().write(values)
        self.check_access('write')
        self.lock_for_update()
        if any(row.state != 'draft' for row in self):
            raise ValidationError(_('Reviewed or voided evidence cannot be changed. Register a new record.'))
        return super().write(dict(self._normalize_evidence(values), draft_editor_id=self.env.uid))

    def _check_review_access(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_crew.group_qualification_reviewer'):
            raise AccessError(_('Only an authorized qualification reviewer can perform this action.'))
        self.lock_for_update()

    def action_review_evidence(self):
        self._check_review_access()
        if self.state != 'draft':
            raise ValidationError(_('Only a draft can be reviewed.'))
        if self.env.user in (self.create_uid, self.draft_editor_id):
            raise AccessError(_('The reviewer must be independent of the creator and last draft editor.'))
        self.employee_id.check_access('read')
        super().write({'state': 'reviewed', 'reviewer_id': self.env.uid, 'reviewed_at': fields.Datetime.now()})
        self._log_event('crew_qualification_reviewed')

    def action_void_evidence(self):
        self._check_review_access()
        if self.state != 'reviewed':
            raise ValidationError(_('Only reviewed evidence can be voided.'))
        super().write({'state': 'void', 'voided_by_id': self.env.uid, 'voided_at': fields.Datetime.now()})
        self._log_event('crew_qualification_voided')

    @api.ondelete(at_uninstall=False)
    def _keep_qualification_history(self):
        raise AccessError(_('Qualification evidence is retained and cannot be deleted.'))
