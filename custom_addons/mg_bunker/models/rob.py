import math

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

from .stock_comparison import authorize_stock


class BunkerPeriod(models.TransientModel):
    _name = 'mg.bunker.rob.wizard'
    _description = 'Fuel Balance Review Between Readings'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='Tank Link', required=True, check_company=True)
    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)
    opening_id = fields.Many2one('mg.bunker.reading', string='Opening Reading', required=True, check_company=True)
    closing_id = fields.Many2one('mg.bunker.reading', string='Closing Reading', required=True, check_company=True)
    opening_at = fields.Datetime(related='opening_id.observed_at', compute_sudo=False, string='Period Start')
    closing_at = fields.Datetime(related='closing_id.observed_at', compute_sudo=False, string='Period End')
    unit_id = fields.Many2one(related='opening_id.uom_id', compute_sudo=False, string='Unit of Measure')
    opening = fields.Float(related='opening_id.quantity', compute_sudo=False, string='Opening Balance')
    closing = fields.Float(related='closing_id.quantity', compute_sudo=False, string='Measured Balance')
    receipts = fields.Float(compute='_compute_period', string='Supplier Receipts')
    inbound = fields.Float(compute='_compute_period', string='Inbound Transfers')
    daily_rate = fields.Float(compute="_compute_period", string='Average Classified Consumption per 24 Hours')
    consumption = fields.Float(compute="_compute_period", string='Classified Consumption')
    outbound = fields.Float(compute='_compute_period', string='Outbound Transfers')
    adjustments = fields.Float(compute='_compute_period', string='Net Inventory Adjustments Under Review')
    other = fields.Float(compute='_compute_period', string='Net Other Movements')
    expected = fields.Float(compute='_compute_period', string='Expected Balance from Movements')
    variance = fields.Float(compute='_compute_period', string='Measured Less Expected')
    review_count = fields.Integer(compute='_compute_period', string='Movements Requiring Classification or Approval')

    @api.constrains('binding_id', 'opening_id', 'closing_id')
    def _validate_period(self):
        authorize_stock(self.env)
        for row in self:
            row.binding_id.check_access('read')
            row.binding_id._validate_native_scope()
            readings = row.opening_id | row.closing_id
            readings.check_access('read')
            if any(r.tank_id != row.binding_id.tank_id or r.uom_id != row.unit_id for r in readings):
                raise ValidationError(_('Choose two readings for the same tank in the same unit.'))
            if row.opening_at >= row.closing_at:
                raise ValidationError(_('The opening reading must precede the closing reading.'))
            if readings.search_count([('correction_of_id', 'in', readings.ids)], limit=1):
                raise ValidationError(_('Use the latest correction of the reading.'))

    def _lines(self):
        self.ensure_one()
        self._validate_period()
        loc = self.binding_id.location_id.id
        return self.env['stock.move.line'].search([
            ('company_id', '=', self.binding_id.company_id.id),
            ('product_id', '=', self.binding_id.tank_id.product_id.id),
            ('state', '=', 'done'), ('date', '>', self.opening_at), ('date', '<=', self.closing_at),
            '|', '&', ('location_id', '=', loc), ('location_dest_id', '!=', loc),
            '&', ('location_dest_id', '=', loc), ('location_id', '!=', loc),
        ])

    @api.depends('binding_id', 'opening_id', 'closing_id')
    def _compute_period(self):
        for row in self:
            totals = dict.fromkeys(('receipts', 'inbound', 'outbound', 'consumption', 'adjustments', 'other'), 0.0)
            review = 0
            complete = row.binding_id and row.opening_id and row.closing_id
            if complete:
                rules = self.env['mg.bunker.consumption.rule'].search([
                    ('binding_id', '=', row.binding_id.id), ('effective_at', '<=', row.closing_at)
                ], order='effective_at asc')
                index = 0
                destination = False
                for line in row._lines().sorted('date'):
                    while index < len(rules) and rules[index].effective_at <= line.date:
                        destination = rules[index].destination_id
                        index += 1
                    incoming = line.location_dest_id == row.binding_id.location_id
                    peer = line.location_id if incoming else line.location_dest_id
                    if line.is_inventory:
                        key = 'adjustments'
                    elif (not incoming and peer == destination and peer.usage == 'production'
                          and peer.company_id == row.binding_id.company_id):
                        key = 'consumption'
                    elif peer.usage in ('internal', 'transit'):
                        key = 'inbound' if incoming else 'outbound'
                    elif incoming and peer.usage == 'supplier':
                        key = 'receipts'
                    else:
                        key = 'other'
                    review += key in ('other', 'adjustments')
                    if not line.product_uom_id._has_common_reference(row.unit_id):
                        raise ValidationError(_('The movement unit is incompatible with the tank unit.'))
                    qty = line.product_uom_id._compute_quantity(line.quantity, row.unit_id, round=False)
                    if not math.isfinite(qty) or qty < 0:
                        raise ValidationError(_('Review the fuel movement quantity.'))
                    totals[key] += qty if incoming or key in ('outbound', 'consumption') else -qty
            for key, value in totals.items():
                row[key] = value
            row.review_count = review
            row.expected = (row.opening + row.receipts + row.inbound - row.outbound
                            - row.consumption + row.adjustments + row.other) if complete else 0
            row.variance = row.closing - row.expected if complete else 0
            row.daily_rate = (row.consumption * 86400 / (row.closing_at - row.opening_at).total_seconds()
                              if complete else 0)

    def action_lines(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('Fuel Movement Details'),
                'res_model': 'stock.move.line', 'view_mode': 'list,form',
                'domain': [('id', 'in', self._lines().ids)], 'context': {'create': False}}


class ConsumptionRule(models.Model):
    _name = 'mg.bunker.consumption.rule'
    _description = 'Fuel Consumption Classification Version'
    _order = 'effective_at desc'
    _rec_name = 'reference'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='Tank Link', required=True,
                                 check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)
    effective_at = fields.Datetime(string='Effective From', required=True)
    destination_id = fields.Many2one('stock.location', string='Consumption Destination', check_company=True,
                                     domain=[('usage', '=', 'production')], ondelete='restrict')
    reference = fields.Char(string='Classification Policy Reference', required=True)
    _unique_start = models.Constraint('UNIQUE(binding_id, effective_at)', 'A version already exists for the tank at this time.')

    @api.model_create_multi
    def create(self, vals_list):
        authorize_stock(self.env)
        rules = super().create(vals_list)
        for rule in rules:
            rule.binding_id.check_access('read')
            rule.binding_id._validate_native_scope()
            dest = rule.destination_id
            if dest:
                dest.check_access('read')
                if dest.usage != 'production' or dest.company_id != rule.binding_id.company_id:
                    raise ValidationError(_("Choose a production consumption location belonging to the tank's company."))
            if not rule.reference.strip():
                raise ValidationError(_('Enter the policy reference.'))
        return rules

    def write(self, vals):
        raise ValidationError(_('Add a new version to change the classification.'))

    def unlink(self):
        raise ValidationError(_('Classification versions cannot be deleted.'))
