from odoo import _, api, fields, models
from odoo.exceptions import AccessError

FINANCE = 'mg_voyage_settlement_evidence.group_voyage_settlement'


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    mg_kpi_delivery_open = fields.Integer(string='Shipments awaiting delivery', compute='_compute_mg_delivery_kpis')
    mg_kpi_delivery_uncontrolled = fields.Integer(string='Shipments without receipt control', compute='_compute_mg_delivery_kpis')
    mg_kpi_finance_total = fields.Integer(string='Linked financial documents', compute='_compute_mg_finance_kpis', groups=FINANCE)
    mg_kpi_finance_open = fields.Integer(string='Documents without matched bank evidence', compute='_compute_mg_finance_kpis', groups=FINANCE)
    mg_kpi_finance_visible = fields.Boolean(compute='_compute_mg_finance_kpis', groups=FINANCE)

    def _mg_kpi_shipments(self, mode):
        self.ensure_one()
        action = self.action_mg_release_shipments()
        domain = action['domain'] + [('state', '!=', 'cancelled')]
        if mode == 'open':
            domain += [('state', '!=', 'delivered')]
        elif mode == 'uncontrolled':
            domain += [('mg_customer_receipt_required', '=', False)]
        action['domain'] = domain
        return action

    def _mg_kpi_financial_source(self):
        self.ensure_one()
        if not self.env.user.has_group(FINANCE):
            raise AccessError(_('Settlement reviewer access is required.'))
        action = self.action_mg_settlement_documents()
        action['context'] = {'create': False, 'edit': False, 'delete': False}
        return action

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_mg_delivery_kpis(self):
        for voyage in self:
            voyage.mg_kpi_delivery_open = voyage.mg_kpi_delivery_uncontrolled = 0
            if not voyage.id:
                continue
            try:
                source = self.env['mg.shipment']
                voyage.mg_kpi_delivery_open = source.search_count(voyage._mg_kpi_shipments('open')['domain'])
                voyage.mg_kpi_delivery_uncontrolled = source.search_count(voyage._mg_kpi_shipments('uncontrolled')['domain'])
            except AccessError:
                # A voyage-only reader does not acquire shipment access through a KPI.
                continue

    @api.depends_context('uid', 'company', 'allowed_company_ids')
    def _compute_mg_finance_kpis(self):
        for voyage in self:
            voyage.mg_kpi_finance_visible = False
            voyage.mg_kpi_finance_total = voyage.mg_kpi_finance_open = 0
            if not voyage.id:
                continue
            try:
                action = voyage._mg_kpi_financial_source()
                documents = self.env[action['res_model']].search(action['domain'])
                unmatched = documents.filtered(lambda row: row.state != 'matched')
            except AccessError:
                continue
            voyage.mg_kpi_finance_total = len(documents)
            voyage.mg_kpi_finance_open = len(unmatched)
            voyage.mg_kpi_finance_visible = True

    def action_mg_kpi_delivery_open(self):
        action = self._mg_kpi_shipments('open')
        return dict(action, name=_('Shipments awaiting delivery'))

    def action_mg_kpi_delivery_uncontrolled(self):
        action = self._mg_kpi_shipments('uncontrolled')
        return dict(action, name=_('Shipments without receipt control'))

    def action_mg_kpi_finance_open(self):
        action = self._mg_kpi_financial_source()
        records = self.env[action['res_model']].search(action['domain'])
        scope = records.filtered(lambda row: row.state != 'matched').ids
        return dict(action, name=_('Documents without matched bank evidence'),
                    domain=action['domain'] + [('id', 'in', scope)])
