from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class SafetyActionPlan(models.Model):
    _inherit = 'mg.safety.action.plan'
    _order = 'effective_due_on, id'

    current_deadline_revision_id = fields.Many2one(
        'mg.safety.due.revision', string='Current due date revision', readonly=True, copy=False,
        ondelete='set null', groups='mg_safety_due_revision.group_deadline_editor',
    )
    deadline_revision_ids = fields.One2many(
        'mg.safety.due.revision', 'plan_id', string='Due date history',
        groups='mg_safety_due_revision.group_deadline_editor',
    )
    effective_due_on = fields.Date(string='Current due date', compute='_compute_effective_due_on', store=True, index=True)

    @api.depends('due_on', 'current_deadline_revision_id.new_due_on')
    def _compute_effective_due_on(self):
        for row in self:
            row.effective_due_on = row.current_deadline_revision_id.new_due_on or row.due_on

    @api.depends('effective_due_on', 'implementation_id')
    @api.depends_context('tz', 'uid')
    def _compute_status(self):
        today = fields.Date.context_today(self)
        for row in self:
            row.status = ('linked' if row.implementation_id else
                          'overdue' if row.effective_due_on and row.effective_due_on < today else 'open')


class SafetyDueRevision(models.Model):
    _name = 'mg.safety.due.revision'
    _description = 'Corrective Action Due Date Revision'
    _inherit = 'mg.safety.filed.record'
    _rec_name = 'new_due_on'
    _order = 'id desc'

    plan_id = fields.Many2one('mg.safety.action.plan', string='Corrective action plan',
                              required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one(related='plan_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='plan_id.vessel_id', store=True, index=True)
    revision_no = fields.Integer(string='Revision number', required=True, readonly=True)
    previous_due_on = fields.Date(string='Previous due date', required=True, readonly=True)
    new_due_on = fields.Date(string='New due date', required=True)
    reason = fields.Text(string='Reason for change', required=True)
    _unique_sequence = models.Constraint(
        'UNIQUE(plan_id, revision_no)', 'The revision number is already used for this plan.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group('mg_safety_due_revision.group_deadline_editor'):
            raise AccessError(_('Only a designated due date editor may file a revision.'))
        prepared = self._prepare_submission(vals_list, {'plan_id', 'new_due_on', 'reason'})
        plan_ids = [vals.get('plan_id') for vals in prepared]
        if len(set(plan_ids)) != len(plan_ids):
            raise ValidationError(_('File only one revision per plan in a single submission.'))
        if not all(plan_ids):
            raise ValidationError(_('Select the original plan.'))
        plans = self.env['mg.safety.action.plan'].browse(sorted(plan_ids))
        plans.check_access('write')
        plans.lock_for_update()
        plans.invalidate_recordset(['current_deadline_revision_id', 'implementation_id'])
        for vals in prepared:
            self._required_text(vals, ('reason',))
            plan = plans.browse(vals['plan_id'])
            case = plan.investigation_id
            case.check_access('read')
            case.event_id.check_access('read')
            if plan.implementation_id:
                raise ValidationError(_('A plan with linked implementation evidence cannot be rescheduled.'))
            current = plan.current_deadline_revision_id
            previous = current.new_due_on or plan.due_on
            due = fields.Date.to_date(vals.get('new_due_on'))
            if not due or due == previous:
                raise ValidationError(_('Enter a date different from the current due date.'))
            vals.update(revision_no=(current.revision_no or 0) + 1, previous_due_on=previous, new_due_on=due)
        revisions = super().create(prepared)
        for revision in revisions:
            revision.plan_id._write_workflow({'current_deadline_revision_id': revision.id})
        return revisions
