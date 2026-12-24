from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class SafetyActionPlan(models.Model):
    _name = 'mg.safety.action.plan'
    _description = 'Maritime Corrective Action Plan'
    _inherit = 'mg.safety.filed.record'
    _order = 'due_on, id'

    name = fields.Char(string='Planned action', required=True)
    investigation_id = fields.Many2one('mg.safety.investigation', required=True, index=True, ondelete='restrict')
    plan_ref = fields.Char(string='Plan reference', required=True)
    responsibility = fields.Char(string='Responsible function', required=True)
    due_on = fields.Date(string='Operational due date', required=True, index=True)
    company_id = fields.Many2one(related='investigation_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='investigation_id.vessel_id', store=True, index=True)
    implementation_id = fields.Many2one('mg.safety.corrective.action', string='Verified implementation',
                                        ondelete='restrict', copy=False)
    linked_by_id = fields.Many2one('res.users', string='Linked by', readonly=True, ondelete='restrict')
    linked_at = fields.Datetime(string='Linked at', readonly=True)
    status = fields.Selection([
        ('open', 'Open'), ('overdue', 'Overdue'), ('linked', 'Evidence linked'),
    ], string='Tracking status', compute='_compute_status')

    _unique_plan_ref = models.Constraint(
        'UNIQUE(investigation_id, plan_ref)', 'This plan reference is already used in the investigation.',
    )
    _unique_implementation = models.Constraint(
        'UNIQUE(implementation_id)', 'This verified implementation is already linked to another plan.',
    )

    @api.depends('due_on', 'implementation_id')
    @api.depends_context('tz', 'uid')
    def _compute_status(self):
        today = fields.Date.context_today(self)
        for row in self:
            row.status = ('linked' if row.implementation_id else
                          'overdue' if row.due_on and row.due_on < today else 'open')

    def _check_planner_role(self):
        if not self.env.user.has_group('mg_safety_action_plan.group_action_planner'):
            raise AccessError(_('Only a designated corrective action planner may change tracking.'))

    @api.model_create_multi
    def create(self, vals_list):
        self._check_planner_role()
        rows = self._prepare_submission(vals_list, {
            'name', 'investigation_id', 'plan_ref', 'responsibility', 'due_on',
        })
        for vals in rows:
            self._required_text(vals, ('name', 'plan_ref', 'responsibility'))
            case = self.env['mg.safety.investigation'].browse(vals.get('investigation_id'))
            if not case or not vals.get('due_on'):
                raise ValidationError(_('Select an investigation and an operational due date.'))
            case.check_access('read')
            case.event_id.check_access('read')
            vals['plan_ref'] = vals['plan_ref'].strip()
        return super().create(rows)

    def write(self, vals):
        if not vals:
            return super().write(vals)
        if vals.keys() != {'implementation_id'} or not vals['implementation_id']:
            raise AccessError(_('The filed plan and its evidence link cannot be altered.'))
        self.ensure_one()
        self.check_access('write')
        self._check_planner_role()
        implementation = self.env['mg.safety.corrective.action'].browse(vals['implementation_id'])
        implementation.check_access('read')
        case = self.investigation_id
        case.check_access('read')
        case.event_id.check_access('read')
        if implementation.investigation_id != case:
            raise ValidationError(_('The implementation must belong to the same investigation.'))
        if not implementation.verified_at or not implementation.verified_by_id:
            raise ValidationError(_('Link an implementation that has been verified independently.'))
        self.lock_for_update()
        self.invalidate_recordset(['implementation_id'])
        if self.implementation_id == implementation:
            return True
        if self.implementation_id:
            raise AccessError(_('The filed plan and its evidence link cannot be altered.'))
        return self._write_workflow({
            'implementation_id': implementation.id, 'linked_by_id': self.env.uid,
            'linked_at': fields.Datetime.now(),
        })
