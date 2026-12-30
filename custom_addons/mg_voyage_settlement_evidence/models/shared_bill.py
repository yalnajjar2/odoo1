"""Observed native bill-line analytics only; never settlement or approval."""
from decimal import Decimal, InvalidOperation

from odoo import _, models
from odoo.exceptions import AccessError, UserError

from .settlement import REVIEW


def _voyage_axis_ratios(distribution, account_roots, root_plan_id, *, require_shared=True):
    """Each native composite key may contain at most one account per root."""
    ratios = {}
    if not isinstance(distribution, dict) or not distribution:
        raise ValueError
    for key, value in distribution.items():
        parts = key.split(',') if isinstance(key, str) else []
        if not parts or any(not p.isascii() or not p.isdecimal() or len(p) > 10 or p[0] == '0' for p in parts):
            raise ValueError
        ids = [int(p) for p in parts]
        if any(i not in account_roots or not account_roots[i] for i in ids):
            raise ValueError
        roots = [account_roots[i] for i in ids]
        if len(set(roots)) != len(roots) or root_plan_id not in roots:
            raise ValueError
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError
        try:
            ratio = Decimal(str(value))
        except InvalidOperation as exc:
            raise ValueError from exc
        if not ratio.is_finite() or not 0 < ratio <= 100 or ratio.as_tuple().exponent < -12:
            raise ValueError
        account_id = ids[roots.index(root_plan_id)]
        ratios[account_id] = ratios.get(account_id, Decimal(0)) + ratio
    if sum(ratios.values()) != 100 or (require_shared and len(ratios) < 2):
        raise ValueError
    return ratios


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def observe_shared_bill_line(self, line_id, root_plan_id):
        """Report an observed percentage and original signed totals, not an allocated cost.

        The plan is explicitly nominated by the reviewer, not a company policy.
        The result has no linkage to settlement evidence, posting or financial close.
        """
        observation, _ratios = self._contractual_bill_source(line_id, root_plan_id, require_shared=True)
        return observation

    def _contractual_bill_source(self, line_id, root_plan_id, *, require_shared=False):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if not self.env.user.has_group(REVIEW) or self.company_id != self.env.company:
            raise AccessError(_('Voyage settlement access is required in the active company.'))
        if any(type(value) is not int or not 0 < value < 2**31 for value in (line_id, root_plan_id)):
            raise UserError(_('Select an original vendor bill line and a root analytic plan.'))

        bad = _('The source is not an eligible shared vendor bill line for this voyage.')
        line = self.env['account.move.line'].search([('id', '=', line_id)], limit=1)
        plan = self.env['account.analytic.plan'].search([('id', '=', root_plan_id)], limit=1)
        if not line or not plan or plan.parent_id:
            raise UserError(bad)
        move = line.move_id
        move.check_access('read')
        if (line.company_id != self.company_id or move.company_id != self.company_id
                or move.move_type != 'in_invoice' or move.state != 'posted'
                or move.reversed_entry_id or line.display_type != 'product'
                or line not in move.invoice_line_ids
                or line.company_currency_id.compare_amounts(line.balance, 0) <= 0
                or line.currency_id.compare_amounts(line.amount_currency, 0) <= 0):
            raise UserError(bad)
        # Check existence only, including records hidden by rules. Do not expose reversal data.
        if self.env['account.move'].sudo().search_count(
            [('reversed_entry_id', '=', move.id), ('state', '=', 'posted')], limit=1
        ):
            raise UserError(bad)

        if self.env['res.company'].sudo().with_context(active_test=False).search_count(
            [('partner_id.commercial_partner_id', '=', move.commercial_partner_id.id)], limit=1
        ):
            raise UserError(bad)

        analytic = self.analytic_account_id
        if not analytic or analytic.company_id != self.company_id or analytic.root_plan_id != plan:
            raise UserError(bad)
        analytic.check_access('read')
        distribution = line.analytic_distribution or {}
        ids = set()
        for key in distribution:
            if not isinstance(key, str):
                raise UserError(bad)
            for part in key.split(','):
                if not part.isascii() or not part.isdecimal() or len(part) > 10 or part[0] == '0':
                    raise UserError(bad)
                if (account_id := int(part)) >= 2**31:
                    raise UserError(bad)
                ids.add(account_id)
        accounts = self.env['account.analytic.account'].with_context(active_test=False).search([
            ('id', 'in', list(ids)), ('company_id', '=', self.company_id.id)])
        if set(accounts.ids) != ids:
            raise UserError(bad)
        roots = {account.id: account.root_plan_id.id for account in accounts}
        try:
            ratios = _voyage_axis_ratios(distribution, roots, plan.id, require_shared=require_shared)
        except ValueError:
            raise UserError(bad) from None
        if analytic.id not in ratios:
            raise UserError(bad)
        # Include hidden and archived voyages; only disclose that the nominated source is ineligible.
        voyage_model = self.with_context(active_test=False)
        voyages = {}
        for account_id in ratios:
            domain = [('company_id', '=', self.company_id.id), ('analytic_account_id', '=', account_id)]
            accessible = voyage_model.search(domain, limit=2)
            if len(accessible) != 1 or voyage_model.sudo().search_count(domain, limit=2) != 1:
                raise UserError(bad)
            accessible.vessel_id.check_access('read')
            voyages[accessible.id] = ratios[account_id]
        return {
            'kind': 'observed_native_analytic_percentage',
            'root_plan_id': plan.id,
            'original_line_id': line.id,
            'observed_percentage': str(ratios[analytic.id]),
            'signed_original_company_balance': line.balance,
            'company_currency_id': line.company_currency_id.id,
            'signed_original_line_currency_amount': line.amount_currency,
            'line_currency_id': line.currency_id.id,
        }, voyages
