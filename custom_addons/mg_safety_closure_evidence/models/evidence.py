from collections import defaultdict

from odoo import api, fields, models


class Investigation(models.Model):
    _inherit = 'mg.safety.investigation'

    closure_plan_visible = fields.Boolean(compute='_compute_closure_availability')
    closure_review_visible = fields.Boolean(compute='_compute_closure_availability')
    closure_plan_ids = fields.Many2many(
        'mg.safety.action.plan', compute='_compute_closure_plans', string='Visible action plans',
        groups='mg_safety_action_plan.group_action_planner',
    )
    closure_implementation_ids = fields.Many2many(
        'mg.safety.corrective.action', compute='_compute_closure_implementations',
        string='Visible implementation evidence',
    )
    closure_review_ids = fields.Many2many(
        'mg.safety.effectiveness.review', compute='_compute_closure_reviews',
        string='Visible effectiveness reviews', groups='mg_safety_effectiveness.group_effectiveness_reviewer',
    )

    def _closure_visible_cases(self):
        return self.filtered(lambda item: isinstance(item.id, int) and item.id)._filtered_access('read')

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_closure_availability(self):
        cases = set(self._closure_visible_cases().ids)
        plans = self.env['mg.safety.action.plan'].has_access('read')
        reviews = self.env['mg.safety.effectiveness.review'].has_access('read')
        for case in self:
            case.closure_plan_visible = plans and case.id in cases
            case.closure_review_visible = reviews and case.id in cases

    def _closure_grouped(self, model_name):
        model = self.env[model_name]
        groups = defaultdict(list)
        cases = self._closure_visible_cases().ids
        if cases and model.has_access('read'):
            for row in model.search([('investigation_id', 'in', cases)]):
                groups[row.investigation_id.id].append(row.id)
        return model, groups

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_closure_plans(self):
        model, groups = self._closure_grouped('mg.safety.action.plan')
        for case in self:
            case.closure_plan_ids = model.browse(groups[case.id])

    @api.depends('action_ids', 'action_ids.verified_at')
    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_closure_implementations(self):
        model, groups = self._closure_grouped('mg.safety.corrective.action')
        for case in self:
            case.closure_implementation_ids = model.browse(groups[case.id])

    @api.depends('action_ids')
    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_closure_reviews(self):
        model = self.env['mg.safety.effectiveness.review']
        groups = defaultdict(list)
        _implementation, actions_by_case = self._closure_grouped('mg.safety.corrective.action')
        parents = {action_id: case_id for case_id, ids in actions_by_case.items() for action_id in ids}
        if parents and model.has_access('read'):
            for row in model.search([('action_id', 'in', list(parents))]):
                groups[parents[row.action_id.id]].append(row.id)
        for case in self:
            case.closure_review_ids = model.browse(groups[case.id])
