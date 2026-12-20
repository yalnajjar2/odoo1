import math

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class BunkerStockMovement(models.Model):
    _name = 'mg.bunker.stock.movement'
    _description = 'مرجع حركة وقود السفينة'
    _inherit = 'mg.company.mixin'
    _rec_name = 'move_id'
    _order = 'movement_date desc, id desc'

    move_id = fields.Many2one('stock.move', string='حركة المخزون الأصلية', required=True, ondelete='restrict', check_company=True, index=True)
    voyage_id = fields.Many2one('mg.voyage', string='الرحلة', required=True, ondelete='restrict', check_company=True, index=True)
    vessel_id = fields.Many2one('mg.vessel', string='السفينة', required=True, ondelete='restrict', check_company=True, readonly=True, index=True)
    product_id = fields.Many2one('product.product', string='الوقود', required=True, ondelete='restrict', check_company=True, readonly=True)
    source_tank_id = fields.Many2one('mg.bunker.tank', string='الخزان المصدر', ondelete='restrict', check_company=True, readonly=True)
    destination_tank_id = fields.Many2one('mg.bunker.tank', string='الخزان المستلم', ondelete='restrict', check_company=True, readonly=True)
    kind = fields.Selection([('inbound', 'وارد إلى الخزان'), ('transfer', 'تحويل بين خزانات السفينة'), ('outbound', 'صادر من الخزان')],
                            string='اتجاه الحركة', required=True, readonly=True)
    quantity_kg = fields.Float(string='الكمية الموثقة بالكيلوغرام', required=True, readonly=True)
    movement_date = fields.Datetime(string='تاريخ الحركة الأصلية عند الربط', required=True, readonly=True)
    _source_unique = models.Constraint('UNIQUE(move_id)', 'سبق ربط حركة المخزون بهذه المنظومة.')
    _positive_mass = models.Constraint('CHECK(quantity_kg > 0)', 'يجب تسجيل حركة بكمية موجبة.')

    @api.model_create_multi
    def create(self, vals_list):
        if not all(self.env.user.has_group(group) for group in (
            'stock.group_stock_manager', 'mg_logistics_core.group_logistics_manager',
        )):
            raise AccessError(_('يلزم دور مدير المخزون ومدير اللوجستيات.'))
        allowed = {'move_id', 'voyage_id'}
        if any(set(vals) - allowed for vals in vals_list) or any(
            key.startswith('default_') and key[8:] in self._fields and key[8:] not in allowed
            for key in self.env.context
        ):
            raise AccessError(_('اتجاه الحركة وكميتها وشركتها تُستخرج من السجلات الأصلية ولا تقبل إدخالًا يدويًا.'))

        result = []
        kg = self.env.ref('uom.product_uom_kgm')
        Tank = self.env['mg.bunker.tank'].with_context(active_test=False)
        for supplied in vals_list:
            move = self.env['stock.move'].browse(supplied.get('move_id', self.env.context.get('default_move_id')))
            voyage = self.env['mg.voyage'].browse(supplied.get('voyage_id', self.env.context.get('default_voyage_id')))
            if len(move) != 1 or len(voyage) != 1:
                raise ValidationError(_('اختر حركة مخزون واحدة ورحلة واحدة.'))
            move.check_access('read')
            voyage.check_access('read')
            voyage.lock_for_update(allow_referencing=True)
            move.lock_for_update(allow_referencing=True)
            if (move.state != 'done' or not voyage.vessel_id or move.company_id != voyage.company_id
                    or move.company_id not in self.env.companies or move.location_id == move.location_dest_id
                    or not move.product_uom._has_common_reference(kg)):
                raise ValidationError(_('يلزم اختيار حركة مكتملة بوحدة كتلة، في شركة الرحلة وبين موقعين مختلفين.'))

            # Look up both endpoint bindings even if one would be hidden by the actor's rules.
            # Reapply normal access before using fields; a hidden tank is never treated as an untracked location.
            authorized_tanks = Tank.browse(Tank.sudo().search([
                ('company_id', '=', move.company_id.id), ('inventory_location_id', 'in', (move.location_id | move.location_dest_id).ids),
            ]).ids)
            authorized_tanks.check_access('read')
            for tank in authorized_tanks:
                if (not tank.active or not tank._inventory_binding_valid()
                        or tank.vessel_id != voyage.vessel_id or tank.product_id != move.product_id):
                    raise ValidationError(_('الخزانات المرتبطة بالحركة يجب أن تكون نشطة وتطابق سفينة الرحلة ومنتج الوقود.'))
            source = authorized_tanks.filtered(lambda tank: tank.inventory_location_id == move.location_id)
            destination = authorized_tanks.filtered(lambda tank: tank.inventory_location_id == move.location_dest_id)
            if not (source or destination):
                raise ValidationError(_('لا يرتبط أي طرف من الحركة بموقع خزان معروف في هذه الشركة.'))
            mass = move.product_uom._compute_quantity(move.quantity, kg, round=False)
            if not math.isfinite(mass) or mass <= 0:
                raise ValidationError(_('كمية الحركة الفعلية يجب أن تكون موجبة ومحددة.'))
            result.append(dict(
                move_id=move.id, voyage_id=voyage.id, vessel_id=voyage.vessel_id.id,
                company_id=move.company_id.id, movement_date=move.date, product_id=move.product_id.id,
                source_tank_id=source.id, destination_tank_id=destination.id, quantity_kg=mass,
                kind='transfer' if source and destination else 'inbound' if destination else 'outbound',
            ))
        return super().create(result)

    def write(self, vals):
        raise UserError(_('مرجع الحركة المحفوظ غير قابل للتعديل.'))

    @api.ondelete(at_uninstall=False)
    def _protect_movement(self):
        raise UserError(_('لا يمكن حذف مرجع حركة وقود محفوظ.'))


class BunkerStockVoyage(models.Model):
    _inherit = 'mg.voyage'

    def write(self, vals):
        if {'vessel_id', 'company_id'} & vals.keys():
            self.check_access('write')
            self.lock_for_update(allow_referencing=True)
            for voyage in self:
                changed = any(key in vals and vals[key] != voyage[key].id for key in ('vessel_id', 'company_id'))
                # Existence only: hidden stock links still prevent changing the voyage identity.
                if changed and self.env['mg.bunker.stock.movement'].sudo().search_count([('voyage_id', '=', voyage.id)], limit=1):
                    raise UserError(_('لا يمكن تغيير سفينة الرحلة أو شركتها بعد توثيق حركة وقود لها.'))
        return super().write(vals)
