import math
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError, UserError


class BunkerTank(models.Model):
    _name = 'mg.bunker.tank'
    _description = 'Marine Fuel Tank'
    _inherit = ['mail.thread', 'mail.activity.mixin']
    _check_company_auto = True

    name = fields.Char(string='Tank Name', required=True, tracking=True)
    code = fields.Char(string='Tank Code', required=True, copy=False, tracking=True)
    active = fields.Boolean(default=True)
    vessel_id = fields.Many2one('mg.vessel', string='Vessel', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='vessel_id.company_id', store=True, index=True)
    product_id = fields.Many2one('product.product', string='Fuel Product', required=True, ondelete='restrict', check_company=True)
    capacity = fields.Float(string='Approved Technical Capacity', required=True, tracking=True)
    uom_id = fields.Many2one('uom.uom', string='Capacity Mass Unit', required=True, ondelete='restrict')
    specification_reference = fields.Char(string='Technical Specification Reference', required=True, tracking=True)
    _code_unique = models.Constraint('UNIQUE(vessel_id, code)', 'This tank code is already used on the same vessel.')

    @api.constrains('vessel_id', 'product_id', 'capacity', 'uom_id', 'code', 'specification_reference')
    def _check_specification(self):
        mass = self.env.ref('uom.product_uom_kgm')
        for tank in self:
            tank.vessel_id.check_access('read')
            tank.product_id.check_access('read')
            if not math.isfinite(tank.capacity) or tank.capacity <= 0:
                raise ValidationError(_('Tank capacity must be a finite positive value.'))
            if not tank.uom_id._has_common_reference(mass):
                raise ValidationError(_('Use a mass unit; do not convert volume to mass without approved density data.'))
            if not tank.product_id.uom_id._has_common_reference(mass):
                raise ValidationError(_('The fuel product must use a compatible mass unit.'))
            if not tank.code.strip() or not tank.specification_reference.strip():
                raise ValidationError(_('Enter the tank code and technical specification reference.'))

    @api.model_create_multi
    def create(self, vals_list):
        # Normalize before SQL uniqueness; do not allow alternate whitespace identities.
        values = [dict(vals, code=vals.get('code', self.env.context.get('default_code', '')).strip().upper()) for vals in vals_list]
        return super().create(values)

    def write(self, vals):
        vals = dict(vals)
        if 'vessel_id' in vals or 'product_id' in vals or 'uom_id' in vals:
            raise UserError(_('The tank identity is fixed. Archive it and create a new record to change the vessel, product, or unit.'))
        if 'code' in vals:
            vals['code'] = vals['code'].strip().upper()
        return super().write(vals)

    def unlink(self):
        raise UserError(_('Archive the tank record to preserve technical traceability.'))


class Attachment(models.Model):
    _inherit = 'ir.attachment'

    @api.model
    def _mg_maritime_models(self):
        return super()._mg_maritime_models() | {'mg.bunker.tank', 'mg.bunker.reading', 'mg.bunker.stock.binding', 'mg.bunker.stock.comparison', 'mg.bunker.comparison.wizard', 'mg.bunker.rob.wizard', 'mg.bunker.consumption.rule'}
