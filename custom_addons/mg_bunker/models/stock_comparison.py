import math
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError


def authorize_stock(env):
    if not env.user.has_group('mg_maritime_security.group_fleet_wide'):
        raise AccessError(_('Fuel inventory comparison requires fleet supervision access.'))
    # No new native stock role is granted and no quantity is read elevated.
    if not env.user.has_group('stock.group_stock_user'):
        raise AccessError(_('The comparison separately requires the standard Inventory User role.'))
    env['stock.quant'].check_access('read')


class StockBinding(models.Model):
    _name = 'mg.bunker.stock.binding'
    _description = 'Fuel Tank Inventory Location Link'
    _rec_name = 'tank_id'
    _check_company_auto = True

    tank_id = fields.Many2one('mg.bunker.tank', string='Tank', required=True, ondelete='restrict', check_company=True)
    location_id = fields.Many2one('stock.location', string='Dedicated Inventory Location', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='tank_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='tank_id.vessel_id', store=True, index=True)
    _tank_unique = models.Constraint('UNIQUE(tank_id)', 'This tank is already linked to an inventory location.')
    _location_unique = models.Constraint('UNIQUE(location_id)', 'This inventory location is already dedicated to another tank.')

    def _validate_native_scope(self):
        authorize_stock(self.env)
        for binding in self:
            binding.tank_id.check_access('read')
            binding.location_id.check_access('read')
            vessel = binding.tank_id.vessel_id
            vessel.check_access('read')
            root = vessel.stock_location_id
            root.check_access('read')
            location = binding.location_id
            if not root or location == root or not location.parent_path.startswith(root.parent_path):
                raise ValidationError(_('Assign a dedicated sublocation within the vessel inventory.'))
            if location.usage != 'internal' or location.company_id != vessel.company_id:
                raise ValidationError(_("The location must be internal and belong to the vessel's company."))
            if self.env['stock.location'].with_context(active_test=False).search_count([('location_id', '=', location.id)], limit=1):
                raise ValidationError(_('The comparison requires a leaf tank location without sublocations.'))
            if not binding.tank_id.product_id.is_storable:
                raise ValidationError(_('The fuel product must support standard inventory tracking.'))

    @api.model_create_multi
    def create(self, vals_list):
        authorize_stock(self.env)
        if any(set(v) - {'tank_id', 'location_id'} for v in vals_list):
            raise AccessError(_('Enter only the tank and location; company and vessel are derived from the source.'))
        if any('default_' + f in self.env.context for f in ('company_id', 'vessel_id')):
            raise AccessError(_('The inventory link source cannot be overridden through context.'))
        records = super().create(vals_list)
        records._validate_native_scope()
        return records

    def write(self, vals):
        raise UserError(_('The inventory link is fixed to preserve the source of comparisons.'))

    def unlink(self):
        raise UserError(_('The tank inventory link cannot be deleted.'))


class StockComparison(models.Model):
    _name = 'mg.bunker.stock.comparison'
    _description = 'Fuel Reading and Inventory Comparison'
    _rec_name = 'reading_id'
    _order = 'id desc'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='Location Link', required=True, ondelete='restrict', check_company=True)
    reading_id = fields.Many2one('mg.bunker.reading', string='Field Reading', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='binding_id.vessel_id', store=True, index=True)
    compared_at = fields.Datetime(string='Transaction Snapshot Comparison Time', required=True, readonly=True)
    observed_at = fields.Datetime(string='Actual Observation Time', required=True, readonly=True)
    actor_id = fields.Many2one('res.users', string='Compared By', required=True, readonly=True, ondelete='restrict')
    observed_quantity = fields.Float(string='Measured Quantity', readonly=True)
    owned_quantity = fields.Float(string='Company Inventory at Comparison', readonly=True)
    consigned_quantity = fields.Float(string='Third-Party Inventory at Comparison', readonly=True)
    variance = fields.Float(string='Measurement Less Total Inventory at Comparison', readonly=True)
    uom_id = fields.Many2one('uom.uom', string='Mass Unit', readonly=True, required=True, ondelete='restrict')
    reason = fields.Text(string='Comparison Purpose', required=True, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Create the comparison through the server action; do not enter inventory balances manually.'))

    @api.model
    def capture(self, binding_id, reading_id, reason):
        self.check_access('create')
        authorize_stock(self.env)
        if any('default_' + field in self.env.context for field in ('company_id', 'vessel_id', 'owned_quantity', 'consigned_quantity', 'observed_quantity', 'variance', 'compared_at', 'actor_id', 'uom_id', 'observed_at')):
            raise AccessError(_('Comparison balances and source cannot be overridden through context.'))
        binding = self.env['mg.bunker.stock.binding'].browse(binding_id).exists()
        reading = self.env['mg.bunker.reading'].browse(reading_id).exists()
        binding.check_access('read'); reading.check_access('read')
        if not binding or not reading or reading.tank_id != binding.tank_id:
            raise ValidationError(_('Select a link and a reading for the same tank.'))
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError(_('Document the comparison purpose.'))
        binding._validate_native_scope()
        tank = binding.tank_id
        product = tank.product_id
        if not product.uom_id._has_common_reference(reading.uom_id):
            raise ValidationError(_('The fuel mass units are incompatible.'))
        # Native quants are authoritative. Exact leaf location, product and
        # company; ownership separated. No sudo, valuation or stock mutation.
        groups = self.env['stock.quant']._read_group([
            ('location_id', '=', binding.location_id.id), ('product_id', '=', product.id),
            ('company_id', '=', binding.company_id.id)], ['owner_id'], ['quantity:sum'])
        owned = sum(qty for owner, qty in groups if not owner)
        consigned = sum(qty for owner, qty in groups if owner)
        owned = product.uom_id._compute_quantity(owned, reading.uom_id, round=False)
        consigned = product.uom_id._compute_quantity(consigned, reading.uom_id, round=False)
        if not all(math.isfinite(v) for v in (owned, consigned)):
            raise ValidationError(_('Standard inventory contains a non-finite quantity. Review the source data.'))
        row = super().create({'binding_id': binding.id, 'reading_id': reading.id,
            'company_id': binding.company_id.id, 'vessel_id': binding.vessel_id.id,
            'compared_at': fields.Datetime.now(), 'observed_at': reading.observed_at,
            'actor_id': self.env.uid, 'observed_quantity': reading.quantity,
            'owned_quantity': owned, 'consigned_quantity': consigned,
            'variance': reading.quantity-owned-consigned, 'uom_id': reading.uom_id.id,
            'reason': reason.strip()})
        return row.id

    def write(self, vals):
        raise UserError(_('This comparison is preserved. Create a new comparison instead of modifying the source.'))

    def unlink(self):
        raise UserError(_('Saved comparisons cannot be deleted.'))


class ComparisonWizard(models.TransientModel):
    _name = 'mg.bunker.comparison.wizard'
    _description = 'Prepare Fuel Inventory Comparison'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='Tank Inventory Link', required=True, check_company=True)
    reading_id = fields.Many2one('mg.bunker.reading', string='Field Reading', required=True, check_company=True)
    reason = fields.Text(string='Comparison Purpose', required=True)

    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)

    def _validate_sources(self):
        authorize_stock(self.env)
        for wizard in self:
            wizard.binding_id.check_access('read')
            wizard.reading_id.check_access('read')
            if wizard.binding_id.tank_id != wizard.reading_id.tank_id:
                raise ValidationError(_('Select the link and reading for the same tank.'))

    @api.model_create_multi
    def create(self, vals_list):
        authorize_stock(self.env)
        records = super().create(vals_list)
        records._validate_sources()
        return records

    def write(self, vals):
        authorize_stock(self.env)
        result = super().write(vals)
        self._validate_sources()
        return result

    def action_capture(self):
        self.ensure_one()
        self.check_access('read')
        record_id = self.env['mg.bunker.stock.comparison'].capture(self.binding_id.id, self.reading_id.id, self.reason)
        return {'type': 'ir.actions.act_window', 'res_model': 'mg.bunker.stock.comparison',
                'res_id': record_id, 'view_mode': 'form', 'target': 'current'}
