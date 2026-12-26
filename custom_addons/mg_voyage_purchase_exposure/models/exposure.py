from datetime import date

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError

PERMITTED = 'mg_voyage_purchase_exposure.group_exposure'
CONTROLLED = frozenset({'company_id', 'currency_id', 'state', 'approved_order_value',
                        'posted_billed_amount', 'open_commitment', 'exposure_amount',
                        'remaining_budget', 'has_overrun', 'blocker', 'create_uid',
                        'create_date', 'write_uid', 'write_date', 'id'})


def fully_allocated(record, analytic):
    key = str(analytic.id)
    return abs(sum(value for keys, value in (record.analytic_distribution or {}).items()
                   if key in keys.split(',')) - 100) < 1e-6


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def action_mg_purchase_exposure(self):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if not self.env.user.has_group(PERMITTED):
            raise AccessError(_('Voyage purchase exposure access is required.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Voyage purchase exposure'),
            'res_model': 'mg.voyage.purchase.exposure', 'view_mode': 'list,form',
            'domain': [('company_id', '=', self.company_id.id), ('voyage_id', '=', self.id)],
            'context': {'default_voyage_id': self.id},
        }


class VoyagePurchaseExposure(models.Model):
    _name = 'mg.voyage.purchase.exposure'
    _description = 'Voyage Scoped Purchase Exposure'
    _rec_name = 'voyage_id'
    _check_company_auto = True

    voyage_id = fields.Many2one('mg.voyage', required=True, check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='voyage_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='company_id.currency_id')
    budget_reference = fields.Char(string='Budget reference', required=True)
    budget_limit = fields.Monetary(string='Reference budget ceiling', required=True)
    purchase_line_ids = fields.One2many('mg.voyage.purchase.exposure.line', 'scope_id')
    approved_order_value = fields.Monetary(compute='_compute_exposure', compute_sudo=False,
                                          string='Confirmed purchase order value')
    posted_billed_amount = fields.Monetary(compute='_compute_exposure', compute_sudo=False,
                                          string='Net posted supplier bill amount')
    open_commitment = fields.Monetary(compute='_compute_exposure', compute_sudo=False,
                                      string='Remaining purchase commitment')
    exposure_amount = fields.Monetary(compute='_compute_exposure', compute_sudo=False,
                                      string='Total purchase exposure')
    remaining_budget = fields.Monetary(compute='_compute_exposure', compute_sudo=False,
                                        string='Remaining reference budget')
    has_overrun = fields.Boolean(compute='_compute_exposure', compute_sudo=False, string='Above reference ceiling')
    state = fields.Selection([('ready', 'Source amounts available'), ('blocked', 'Source review required')],
                             compute='_compute_exposure', compute_sudo=False)
    blocker = fields.Text(compute='_compute_exposure', compute_sudo=False)

    _one_per_voyage = models.Constraint('UNIQUE(voyage_id)', 'Use one purchase exposure scope per voyage.')
    _positive_budget = models.Constraint('CHECK(budget_limit > 0)', 'The reference ceiling must be positive.')

    @api.constrains('budget_reference')
    def _check_budget_ref(self):
        if any(not (record.budget_reference or '').strip() for record in self):
            raise ValidationError(_('Enter a traceable budget reference.'))

    @api.model_create_multi
    def create(self, vals_list):
        if any(CONTROLLED & vals.keys() for vals in vals_list) or any(
                'default_' + name in self.env.context for name in CONTROLLED):
            raise AccessError(_('Amounts and source state are calculated from original documents.'))
        rows = super().create(vals_list)
        for row in rows:
            row.voyage_id.check_access('read')
            row.voyage_id.vessel_id.check_access('read')
        return rows

    def write(self, vals):
        if {'voyage_id', 'budget_reference', 'budget_limit'} & vals.keys() or CONTROLLED & vals.keys():
            raise AccessError(_('The reference ceiling and voyage scope are retained as entered; use the authorized budget process for changes.'))
        return super().write(vals)

    def unlink(self):
        raise AccessError(_('Purchase exposure history cannot be deleted.'))

    def _compute_exposure(self):
        for record in self:
            for field in ('approved_order_value', 'posted_billed_amount', 'open_commitment',
                          'exposure_amount', 'remaining_budget'):
                record[field] = 0.0
            record.has_overrun = False
            record.state = 'blocked'
            record.blocker = False
            try:
                record.voyage_id.check_access('read')
                record.voyage_id.vessel_id.check_access('read')
                if not record.purchase_line_ids:
                    raise ValidationError(_('Link at least one original purchase order line.'))
                data = [row._amounts() for row in record.purchase_line_ids]
            except AccessError:
                record.blocker = _('Access to one or more original purchasing or accounting records is missing.')
                continue
            except ValidationError as issue:
                record.blocker = str(issue)
                continue
            record.approved_order_value = sum(row[0] for row in data)
            record.posted_billed_amount = sum(row[1] for row in data)
            record.open_commitment = sum(row[2] for row in data)
            record.exposure_amount = record.currency_id.round(record.posted_billed_amount + record.open_commitment)
            record.remaining_budget = record.currency_id.round(record.budget_limit - record.exposure_amount)
            record.has_overrun = record.currency_id.compare_amounts(record.remaining_budget, 0) < 0
            record.state = 'ready'


class VoyagePurchaseExposureLine(models.Model):
    _name = 'mg.voyage.purchase.exposure.line'
    _description = 'Voyage Purchase Exposure Source Line'
    _rec_name = 'purchase_line_id'
    _check_company_auto = True

    scope_id = fields.Many2one('mg.voyage.purchase.exposure', required=True, check_company=True,
                               ondelete='restrict', index=True)
    company_id = fields.Many2one(related='scope_id.company_id', store=True, index=True)
    purchase_line_id = fields.Many2one('purchase.order.line', required=True, check_company=True,
                                       ondelete='restrict', index=True)

    _native_line_once = models.Constraint('UNIQUE(purchase_line_id)', 'An entire purchase line can belong to only one voyage scope.')

    @api.model_create_multi
    def create(self, vals_list):
        if any(CONTROLLED & vals.keys() for vals in vals_list) or any(
                'default_' + name in self.env.context for name in CONTROLLED):
            raise AccessError(_('Amounts and source state are calculated from original documents.'))
        rows = super().create(vals_list)
        for row in rows:
            row.scope_id.check_access('read')
            row.scope_id.voyage_id.check_access('read')
            row.scope_id.voyage_id.vessel_id.check_access('read')
            row._check_allocated_source()
        return rows

    def write(self, vals):
        raise AccessError(_('The original purchase line cannot be reassigned.'))

    def unlink(self):
        raise AccessError(_('The original purchase line reference cannot be deleted.'))

    def _check_allocated_source(self):
        self.ensure_one()
        line = self.purchase_line_id
        line.check_access('read')
        line.order_id.check_access('read')
        analytic = self.scope_id.voyage_id.analytic_account_id
        if (line.company_id != self.company_id or line.display_type or line.price_subtotal <= 0
                or not analytic or analytic.company_id != self.company_id or not fully_allocated(line, analytic)):
            raise ValidationError(_('Use a positive original purchase line fully allocated to this voyage in the same company.'))
        return analytic

    def _amounts(self):
        analytic = self._check_allocated_source()
        line, company = self.purchase_line_id, self.company_id
        order = line.order_id
        posted = line.invoice_lines.filtered(lambda row: row.move_id.state == 'posted'
                                            and row.move_id.move_type in ('in_invoice', 'in_refund')
                                            and row.display_type == 'product')
        posted.check_access('read')
        reversals = posted.move_id.filtered(lambda move: move.move_type == 'in_invoice').reversal_move_ids.filtered(
            lambda move: move.state == 'posted')
        if any(not row.purchase_line_id for row in reversals.invoice_line_ids.filtered(
                lambda row: row.display_type == 'product')):
            raise ValidationError(_('A posted credit note is missing its original purchase line link.'))
        if any(row.company_id != company or row.move_id.currency_id != order.currency_id
               or not fully_allocated(row, analytic) for row in posted):
            raise ValidationError(_('A posted bill differs in currency or voyage allocation; review the native documents.'))
        order_amount = line.price_subtotal if order.state == 'purchase' and order.date_approve else 0.0
        native_billed = sum(row.price_subtotal * (-1 if row.move_id.move_type == 'in_refund' else 1)
                            for row in posted)
        if order.currency_id.compare_amounts(native_billed, 0) < 0:
            raise ValidationError(_('Posted credits exceed posted bills for this purchase line.'))
        fx_date = fields.Date.to_date(order.date_approve or order.date_order or date.today())
        approved = order.currency_id._convert(order_amount, company.currency_id, company, fx_date)
        remaining = order.currency_id._convert(
            max(0, order_amount - native_billed), company.currency_id, company, fx_date)
        return approved, company.currency_id.round(sum(posted.mapped('balance'))), remaining
