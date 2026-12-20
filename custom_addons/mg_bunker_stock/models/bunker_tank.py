from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class BunkerTank(models.Model):
    _inherit = 'mg.bunker.tank'

    inventory_location_id = fields.Many2one(
        'stock.location', string='موقع الخزان في المخزون', ondelete='restrict',
        check_company=True, copy=False, index=True, tracking=True,
        domain="[('usage', '=', 'internal'), ('company_id', '=', company_id)]",
        groups='stock.group_stock_user',
    )
    book_balance_available = fields.Boolean(
        compute='_compute_book_balance', groups='stock.group_stock_user', compute_sudo=False,
    )
    book_balance = fields.Float(
        string='الرصيد الدفتري الحالي بوحدة الخزان', compute='_compute_book_balance',
        groups='stock.group_stock_user', compute_sudo=False,
    )
    _inventory_location_unique = models.Constraint(
        'UNIQUE(inventory_location_id)', 'موقع المخزون مرتبط بالفعل بخزان آخر.',
    )

    def _inventory_binding_valid(self):
        self.ensure_one()
        location = self.inventory_location_id
        return bool(
            location and location.active and location.usage == 'internal'
            and location.company_id and location.company_id == self.company_id
            and self.product_id.is_storable
            and self.product_id.uom_id._has_common_reference(self.uom_id)
        )

    @api.constrains('inventory_location_id')
    def _check_inventory_binding(self):
        for tank in self:
            if tank.inventory_location_id and not tank._inventory_binding_valid():
                raise ValidationError(_(
                    'اختر موقعًا داخليًا نشطًا تابعًا لشركة الخزان ومنتج وقود قابلًا للتخزين بوحدة متوافقة.'
                ))

    @api.model_create_multi
    def create(self, vals_list):
        if (
            any('inventory_location_id' in vals for vals in vals_list)
            or self.env.context.get('default_inventory_location_id')
        ) and not self.env.user.has_group('stock.group_stock_manager'):
            raise AccessError(_('يلزم دور مدير المخزون لربط موقع الخزان.'))
        return super().create(vals_list)

    def write(self, vals):
        if 'inventory_location_id' in vals:
            if not self.env.user.has_group('stock.group_stock_manager'):
                raise AccessError(_('يلزم دور مدير المخزون لربط موقع الخزان.'))
            for tank in self:
                if tank.inventory_location_id and tank.inventory_location_id.id != vals['inventory_location_id']:
                    raise ValidationError(_('لا يمكن استبدال موقع مخزون خزان سبق ربطه أو فصله.'))
        return super().write(vals)

    @api.depends('inventory_location_id', 'inventory_location_id.active',
                 'inventory_location_id.usage', 'inventory_location_id.company_id',
                 'company_id', 'product_id.is_storable', 'product_id.uom_id', 'uom_id')
    def _compute_book_balance(self):
        Quant = self.env['stock.quant']
        for tank in self:
            tank.book_balance_available = tank._inventory_binding_valid()
            tank.book_balance = 0
            if tank.book_balance_available:
                # Exact location; reservations are not physical departures.
                [(quantity,)] = Quant._read_group(
                    [('location_id', '=', tank.inventory_location_id.id),
                     ('product_id', '=', tank.product_id.id),
                     ('company_id', '=', tank.company_id.id)],
                    aggregates=['quantity:sum'],
                )
                tank.book_balance = tank.product_id.uom_id._compute_quantity(
                    quantity or 0, tank.uom_id, round=False,
                )
