from unicodedata import normalize

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.addons.mg_voyage_purchase_exposure.models.exposure import fully_allocated

ROLE = 'mg_voyage_intercompany_check.group_intercompany_reviewer'
SERVER = frozenset({'status', 'currency_id', 'total_difference', 'untaxed_difference',
                    'show_amounts', 'create_uid', 'create_date', 'write_uid', 'write_date', 'id'})


def ref_key(text):
    return normalize('NFKC', (text or '').strip()).casefold()


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def action_mg_intercompany_pairs(self):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        if not self.env.user.has_group(ROLE):
            raise AccessError(_('Intercompany financial review access is required.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('Intercompany invoice checks'),
            'res_model': 'mg.voyage.intercompany.invoice', 'view_mode': 'list,form',
            'domain': [('voyage_id', '=', self.id), ('seller_company_id', '=', self.company_id.id)],
            'context': {'default_voyage_id': self.id, 'default_seller_company_id': self.company_id.id},
        }


class IntercompanyInvoice(models.Model):
    _name = 'mg.voyage.intercompany.invoice'
    _description = 'Voyage Intercompany Invoice Check'
    _rec_name = 'seller_invoice_id'
    # Deliberately not _check_company_auto: the source records belong to two
    # different entities, each verified below with access and exact company checks.
    _order = 'id desc'

    voyage_id = fields.Many2one('mg.voyage', required=True, ondelete='restrict', index=True)
    seller_company_id = fields.Many2one('res.company', string='Service provider company', required=True, ondelete='restrict', index=True)
    buyer_company_id = fields.Many2one('res.company', string='Service recipient company', required=True, ondelete='restrict', index=True)
    seller_invoice_id = fields.Many2one('account.move', string='Provider customer invoice', required=True, ondelete='restrict', index=True)
    buyer_bill_id = fields.Many2one('account.move', string='Recipient supplier bill', required=True, ondelete='restrict', index=True)
    review_note = fields.Text(string='Source and policy reference')
    currency_id = fields.Many2one('res.currency', compute='_compute_check', compute_sudo=False)
    total_difference = fields.Monetary(string='Gross invoice difference', compute='_compute_check', compute_sudo=False)
    untaxed_difference = fields.Monetary(string='Untaxed invoice difference', compute='_compute_check', compute_sudo=False)
    show_amounts = fields.Boolean(compute='_compute_check', compute_sudo=False)
    status = fields.Selection([
        ('pending', 'Documents not both posted'), ('reversed', 'Reversal requires review'),
        ('reference', 'Counterparty or reference differs'), ('currency', 'Currencies differ'),
        ('amount', 'Invoice amounts differ'), ('matched', 'Original documents agree'),
        ('restricted', 'Source access is incomplete'),
    ], compute='_compute_check', compute_sudo=False, string='Document check')

    _unique_seller_invoice = models.Constraint('UNIQUE(seller_invoice_id)', 'This provider invoice is already linked.')
    _unique_buyer_bill = models.Constraint('UNIQUE(buyer_bill_id)', 'This recipient bill is already linked.')
    _different_companies = models.Constraint('CHECK(seller_company_id <> buyer_company_id)', 'Use two distinct legal companies.')

    def _authorize_source(self):
        self.ensure_one()
        if self.seller_company_id not in self.env.companies or self.buyer_company_id not in self.env.companies:
            raise AccessError(_('Enable and obtain access to both companies before reviewing the pair.'))
        self.voyage_id.check_access('read')
        self.voyage_id.vessel_id.check_access('read')
        self.seller_invoice_id.check_access('read')
        self.buyer_bill_id.check_access('read')

    def _structure_valid(self):
        self.ensure_one()
        analytic = self.voyage_id.analytic_account_id
        source_lines = self.seller_invoice_id.invoice_line_ids.filtered(lambda line: line.display_type == 'product')
        return (analytic and analytic.company_id == self.seller_company_id and source_lines
                and all(fully_allocated(line, analytic) for line in source_lines)
                and self.seller_company_id != self.buyer_company_id
                and self.voyage_id.company_id == self.seller_company_id
                and self.seller_invoice_id.company_id == self.seller_company_id
                and self.buyer_bill_id.company_id == self.buyer_company_id
                and self.seller_invoice_id.move_type == 'out_invoice'
                and self.buyer_bill_id.move_type == 'in_invoice')

    @api.model_create_multi
    def create(self, vals_list):
        if any(SERVER & vals.keys() for vals in vals_list) or any(
                'default_' + name in self.env.context for name in SERVER):
            raise AccessError(_('Intercompany check results are calculated from native records.'))
        result = super().create(vals_list)
        for row in result:
            row._authorize_source()
            if not row._structure_valid():
                raise ValidationError(_('Use the customer invoice fully allocated to this voyage and the supplier bill from the other company.'))
        return result

    def write(self, vals):
        self.check_access('write')
        if set(vals) - {'review_note'}:
            raise AccessError(_('Source links are retained for audit and cannot be reassigned.'))
        return super().write(vals)

    def unlink(self):
        raise AccessError(_('Intercompany review links cannot be deleted.'))

    @api.depends('seller_invoice_id.state', 'buyer_bill_id.state', 'seller_invoice_id.name',
                 'buyer_bill_id.ref', 'seller_invoice_id.partner_id', 'buyer_bill_id.partner_id',
                 'seller_invoice_id.currency_id', 'buyer_bill_id.currency_id',
                 'seller_invoice_id.amount_total', 'buyer_bill_id.amount_total', 'voyage_id.analytic_account_id',
                 'seller_invoice_id.invoice_line_ids.analytic_distribution',
                 'seller_invoice_id.amount_untaxed', 'buyer_bill_id.amount_untaxed',
                 'seller_invoice_id.reversal_move_ids.state', 'buyer_bill_id.reversal_move_ids.state')
    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_check(self):
        for row in self:
            row.currency_id = False
            row.show_amounts = False
            row.total_difference = 0
            row.untaxed_difference = 0
            row.status = 'restricted'
            try:
                row._authorize_source()
            except AccessError:
                continue
            seller, buyer = row.seller_invoice_id, row.buyer_bill_id
            if not row._structure_valid():
                row.status = 'reference'
            elif seller.state == 'cancel' or buyer.state == 'cancel' or (
                    seller | buyer).reversal_move_ids.filtered(lambda move: move.state == 'posted'):
                row.status = 'reversed'
            elif seller.state != 'posted' or buyer.state != 'posted':
                row.status = 'pending'
            elif (seller.partner_id != row.buyer_company_id.partner_id
                    or buyer.partner_id != row.seller_company_id.partner_id
                    or not ref_key(seller.name) or ref_key(seller.name) == '/'
                    or ref_key(buyer.ref) != ref_key(seller.name)):
                row.status = 'reference'
            elif seller.currency_id != buyer.currency_id:
                row.status = 'currency'
            else:
                currency = seller.currency_id
                row.currency_id = currency
                row.show_amounts = True
                row.total_difference = currency.round(buyer.amount_total - seller.amount_total)
                row.untaxed_difference = currency.round(buyer.amount_untaxed - seller.amount_untaxed)
                row.status = ('matched' if currency.compare_amounts(seller.amount_total, 0) > 0
                    and currency.is_zero(row.total_difference) and currency.is_zero(row.untaxed_difference)
                    else 'amount')

