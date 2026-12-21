from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


BASIS = [
    ('stock_mass', 'كمية منفّذة بوحدة وزن'),
    ('product_reference', 'محسوب من وزن الصنف المرجعي عند التنفيذ'),
    ('unknown', 'لا يوجد وزن موثق'),
]


class StockMove(models.Model):
    _inherit = 'stock.move'

    mg_road_mass_snapshot = fields.Json(
        string='بيانات الوزن عند تنفيذ الحركة', readonly=True, copy=False,
        groups='stock.group_stock_user',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if ('default_mg_road_mass_snapshot' in self.env.context
                or any('mg_road_mass_snapshot' in vals for vals in vals_list)):
            raise AccessError(_('وزن الحركة يُثبّت عند تنفيذ إذن المخزون فقط.'))
        return super().create(vals_list)

    def write(self, vals):
        if 'mg_road_mass_snapshot' in vals:
            raise AccessError(_('لا تعدّل لقطة وزن حركة منفّذة.'))
        return super().write(vals)

    def _mg_road_capture_mass(self, use_current_product_reference=False):
        self.ensure_one()
        unit = self.product_uom
        kg = self.env.ref('uom.product_uom_kgm')
        quantity = self.quantity
        basis, total = 'unknown', 0
        if not quantity or not isfinite(quantity) or quantity <= 0 or not unit:
            return {'basis': basis, 'kg': total, 'quantity': quantity,
                    'product': self.product_id.id, 'uom': unit.id}
        if unit._has_common_reference(kg):
            total = unit._compute_quantity(quantity, kg, round=False)
            basis = 'stock_mass'
        elif use_current_product_reference and self.product_id.weight > 0:
            product = self.product_id
            base_unit = product.uom_id
            if unit._has_common_reference(base_unit):
                source_weight_unit = self.env['product.template']._get_weight_uom_id_from_ir_config_parameter()
                count = unit._compute_quantity(quantity, base_unit, round=False)
                total = count * source_weight_unit._compute_quantity(product.weight, kg, round=False)
                basis = 'product_reference'
        if not isfinite(total) or total <= 0:
            basis, total = 'unknown', 0
        return {'basis': basis, 'kg': total, 'quantity': quantity,
                'product': self.product_id.id, 'uom': unit.id}

    def _action_done(self, cancel_backorder=False):
        done = super()._action_done(cancel_backorder=cancel_backorder)
        # The standard operation already authorized and executed these moves.
        # Only the technical evidence field is written here with elevated rights.
        for move in done.sudo().filtered(lambda m: (
                m.state == 'done' and m.quantity > 0 and m.sale_line_id and m.picking_id
                and (m.picking_type_id.code == 'outgoing'
                     or m.picking_type_id == m.picking_type_id.warehouse_id.pack_type_id)
                and not m.mg_road_mass_snapshot)):
            values = move._mg_road_capture_mass(use_current_product_reference=True)
            super(StockMove, move).write({'mg_road_mass_snapshot': values})
        return done


class TransportLine(models.Model):
    _inherit = 'mg.transport.order.line'

    mg_stock_weight_basis = fields.Selection(BASIS, string='مصدر وزن البضاعة', readonly=True, copy=False)
    mg_stock_weight_kg = fields.Float(string='وزن البضاعة (كغ)', digits=(16, 6), readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        owned = {'mg_stock_weight_basis', 'mg_stock_weight_kg'}
        if (any(owned & vals.keys() for vals in vals_list)
                or any('default_' + name in self.env.context for name in owned)):
            raise AccessError(_('تُستورد نتائج الوزن من الإذن المخزني فقط.'))
        return super().create(vals_list)

    def write(self, vals):
        if {'mg_stock_weight_basis', 'mg_stock_weight_kg'} & vals.keys():
            raise AccessError(_('لا تعدّل وزنًا مثبتًا من إذن المخزون.'))
        return super().write(vals)

    @api.model
    def _create_loading_snapshot(self, order, payload):
        rows = []
        for original in payload:
            vals = dict(original)
            move = self.env['stock.move'].browse(vals['mg_loading_move_id'])
            move.check_access('read')
            if (move.picking_id != order.mg_loading_picking_id or move.state != 'done'
                    or move.company_id != order.company_id
                    or move.product_id.id != vals['product_id'] or move.product_uom.id != vals['uom_id']
                    or move.product_uom.compare(move.quantity, vals['quantity']) != 0):
                raise ValidationError(_('تغيّرت بيانات حركة المخزون؛ أعد مراجعة الإذن.'))
            snapshot = move.mg_road_mass_snapshot
            # Historical mass-unit movements still contain their executed weight.
            # Never use today's product data to fill a historical non-mass movement.
            weight = snapshot or move._mg_road_capture_mass()
            if (weight['product'] != move.product_id.id or weight['uom'] != move.product_uom.id
                    or move.product_uom.compare(weight['quantity'], vals['quantity']) != 0):
                raise ValidationError(_('تغيّر الصنف أو الكمية بعد تثبيت الوزن. راجع المستند الأصلي.'))
            total = weight['kg'] if weight['basis'] != 'unknown' else 0
            vals.update(mg_stock_weight_basis=weight['basis'], mg_stock_weight_kg=total,
                        unit_weight_kg=total / vals['quantity'] if total else 0)
            rows.append(vals)
        return super()._create_loading_snapshot(order, rows)


class TransportOrder(models.Model):
    _inherit = 'mg.transport.order'

    mg_loading_net_weight_kg = fields.Float(
        string='إجمالي وزن الإذن (كغ)', digits=(16, 6), compute='_compute_mg_loading_mass')
    mg_loading_mass_state = fields.Selection([
        ('not_applicable', 'غير مطبق'),
        ('incomplete', 'وزن غير مكتمل'),
        ('reference', 'يتضمن وزنًا مرجعيًا'),
        ('recorded', 'كل الكميات منفذة بوحدة وزن'),
    ], string='مصدر إجمالي الوزن', compute='_compute_mg_loading_mass')

    @api.depends('mg_loading_picking_id', 'line_ids.mg_stock_weight_basis', 'line_ids.mg_stock_weight_kg')
    def _compute_mg_loading_mass(self):
        for order in self:
            lines = order.line_ids
            order.mg_loading_net_weight_kg = 0
            if not order.mg_loading_picking_id:
                order.mg_loading_mass_state = 'not_applicable'
            elif not lines or any(not line.mg_stock_weight_basis or line.mg_stock_weight_basis == 'unknown'
                                for line in lines):
                order.mg_loading_mass_state = 'incomplete'
            else:
                order.mg_loading_mass_state = ('reference' if any(
                    line.mg_stock_weight_basis == 'product_reference' for line in lines) else 'recorded')
                order.mg_loading_net_weight_kg = sum(lines.mapped('mg_stock_weight_kg'))


class Company(models.Model):
    _inherit = 'res.company'

    mg_enforce_native_road_weight = fields.Boolean(
        string='إلزام الوزن المخزني في فحص جاهزية النقل',
        help='لا يستخدم فحص الجاهزية وزنًا مدخلًا يدويًا؛ يعرض الوزن المرجعي دون اعتباره وزنًا منفذًا بوحدة كتلة.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if (self.env.context.get('default_mg_enforce_native_road_weight')
                or any('mg_enforce_native_road_weight' in vals for vals in vals_list)):
            self._mg_check_mass_policy_permission()
        return super().create(vals_list)

    def write(self, vals):
        if 'mg_enforce_native_road_weight' in vals:
            self._mg_check_mass_policy_permission()
        return super().write(vals)

    @api.model
    def _mg_check_mass_policy_permission(self):
        if not self.env.su and not self.env.user.has_group('base.group_system'):
            raise AccessError(_('تفعيل ضابط الوزن المخزني من صلاحيات مسؤول النظام.'))


class RoadReadiness(models.TransientModel):
    _inherit = 'mg.road.readiness.wizard'

    mg_weight_from_stock = fields.Boolean(related='fare_id.company_id.mg_enforce_native_road_weight')

    def _mg_authoritative_batch_mass(self):
        orders = self.fare_id.order_ids
        if not orders or any(order.mg_loading_mass_state != 'recorded' for order in orders):
            return False
        return sum(orders.mapped('mg_loading_net_weight_kg'))

    @api.onchange('fare_id')
    def _mg_display_weight_from_stock(self):
        if self.mg_weight_from_stock:
            self.payload_kg = self._mg_authoritative_batch_mass() or 0

    def action_check(self):
        self.ensure_one()
        self.check_access('write')
        if self.mg_weight_from_stock:
            if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
                raise AccessError(_('التحقق المبدئي من صلاحيات مدير النقل.'))
            mass = self._mg_authoritative_batch_mass()
            if not mass:
                raise UserError(_('لا يكفي وزن مرجعي أو ناقص لفحص السعة. استخدم كمية منفّذة بوحدة وزنية من الإذن المخزني.'))
            self.payload_kg = mass
        return super().action_check()
