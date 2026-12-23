import math

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import float_compare


class MarineReceiptReview(models.Model):
    _name = 'mg.marine.receipt.review'
    _description = 'فحص استلام إمداد بحري'
    _check_company_auto = True
    _order = 'reviewed_at desc, id desc'
    _rec_name = 'move_id'

    move_id = fields.Many2one('stock.move', string='حركة الاستلام', required=True,
                              ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one('res.company', string='الشركة', required=True, readonly=True, index=True)
    supply_id = fields.Many2one('mg.marine.requisition', string='طلب الإمداد', required=True, readonly=True,
                                ondelete='restrict', check_company=True, index=True)
    product_id = fields.Many2one('product.product', string='الصنف', required=True,
                                 ondelete='restrict', readonly=True)
    unit_id = fields.Many2one('uom.uom', string='وحدة القياس', required=True, ondelete='restrict', readonly=True)
    received_qty = fields.Float(string='الكمية المستلمة وقت الفحص', required=True, readonly=True,
                                digits='Product Unit')
    outcome = fields.Selection([('conforming', 'مطابق'), ('exception', 'فرق يتطلب مراجعة')],
                               string='نتيجة الفحص', required=True)
    notes = fields.Text(string='الملاحظات ودليل الفحص', required=True)
    reviewer_id = fields.Many2one('res.users', string='المراجع', required=True, ondelete='restrict', readonly=True)
    reviewed_at = fields.Datetime(string='وقت تسجيل الفحص', required=True, readonly=True)

    _one_per_move = models.Constraint('UNIQUE(move_id)', 'حركة الاستلام مفحوصة مسبقًا.')

    @api.model_create_multi
    def create(self, vals_list):
        self.browse().check_access('create')
        needed = ('stock.group_stock_manager', 'purchase.group_purchase_user',
                  'mg_maritime_security.group_fleet_wide')
        if not all(self.env.user.has_group(group) for group in needed):
            raise AccessError(_('يلزم دور مدير المخزون والمشتريات والإشراف على الأسطول لتسجيل الفحص.'))
        keys = {'move_id', 'outcome', 'notes'}
        if any(set(vals) - keys for vals in vals_list):
            raise AccessError(_('لا يمكن تعيين هوية المراجع أو بيانات الاستلام يدويًا.'))
        prepared = []
        for vals in vals_list:
            move = self.env['stock.move'].browse(vals.get('move_id')).exists()
            if not move:
                raise ValidationError(_('حدد حركة استلام بحرية مكتملة.'))
            move.check_access('read')
            pick, line = move.picking_id, move.purchase_line_id
            order = line.order_id
            supply = order.mg_supply_id
            for source in (pick, line, order, supply):
                source.check_access('read')
            if not (pick and supply and supply.winner_id == order and order.state == 'purchase'
                    and move.state == 'done' and pick.state == 'done' and pick.picking_type_code == 'incoming'
                    and not move.origin_returned_move_id
                    and move.location_id.usage == 'supplier' and move.location_dest_id.usage in ('internal', 'transit')
                    and move.company_id == supply.company_id == order.company_id
                    and move.product_id == line.product_id == supply.product_id
                    and math.isfinite(move.quantity)
                    and float_compare(move.quantity, 0, precision_rounding=move.product_uom.rounding) > 0):
                raise ValidationError(_('الفحص مرتبط بحركة استلام فعلية مكتملة من عرض الإمداد المختار، لا بحركة إرجاع.'))
            if self.env.user in (supply.create_uid | supply.reviewer_id | order.create_uid):
                raise AccessError(_('لا يجوز لمن أنشأ الطلب أو العرض أو اختار المورد تسجيل فحص الاستلام.'))
            notes = vals.get('notes')
            if not isinstance(notes, str) or not notes.strip() or vals.get('outcome') not in ('conforming', 'exception'):
                raise ValidationError(_('حدد نتيجة الفحص وسجّل ملاحظاته.'))
            if self.search_count([('move_id', '=', move.id)]):
                raise ValidationError(_('حركة الاستلام مفحوصة مسبقًا.'))
            prepared.append(dict(move_id=move.id, company_id=move.company_id.id,
                                 supply_id=supply.id, product_id=move.product_id.id, unit_id=move.product_uom.id,
                                 received_qty=move.quantity, outcome=vals['outcome'], notes=notes.strip(),
                                 reviewer_id=self.env.uid, reviewed_at=fields.Datetime.now()))
        return super(MarineReceiptReview, self.with_context({
            key: value for key, value in self.env.context.items() if not key.startswith('default_')
        })).create(prepared)

    def write(self, vals):
        raise AccessError(_('الفحص المحفوظ لا يقبل التعديل.'))

    @api.ondelete(at_uninstall=False)
    def _no_manual_deletion(self):
        raise AccessError(_('لا يجوز حذف دليل الفحص.'))
