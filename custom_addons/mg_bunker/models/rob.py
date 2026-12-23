import math

from odoo import api, fields, models, _
from odoo.exceptions import ValidationError

from .stock_comparison import authorize_stock


class BunkerPeriod(models.TransientModel):
    _name = 'mg.bunker.rob.wizard'
    _description = 'مراجعة رصيد الوقود بين قراءتين'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='ربط الخزان', required=True, check_company=True)
    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)
    opening_id = fields.Many2one('mg.bunker.reading', string='قراءة البداية', required=True, check_company=True)
    closing_id = fields.Many2one('mg.bunker.reading', string='قراءة النهاية', required=True, check_company=True)
    opening_at = fields.Datetime(related='opening_id.observed_at', compute_sudo=False, string='بداية الفترة')
    closing_at = fields.Datetime(related='closing_id.observed_at', compute_sudo=False, string='نهاية الفترة')
    unit_id = fields.Many2one(related='opening_id.uom_id', compute_sudo=False, string='وحدة القياس')
    opening = fields.Float(related='opening_id.quantity', compute_sudo=False, string='الرصيد الافتتاحي')
    closing = fields.Float(related='closing_id.quantity', compute_sudo=False, string='الرصيد المقاس')
    receipts = fields.Float(compute='_compute_period', string='وارد من الموردين')
    inbound = fields.Float(compute='_compute_period', string='تحويلات واردة')
    daily_rate = fields.Float(compute="_compute_period", string="متوسط الاستهلاك المصنف لكل ٢٤ ساعة")
    consumption = fields.Float(compute="_compute_period", string="الاستهلاك المصنف")
    outbound = fields.Float(compute='_compute_period', string='تحويلات صادرة')
    adjustments = fields.Float(compute='_compute_period', string='صافي الجرد قيد المراجعة')
    other = fields.Float(compute='_compute_period', string='صافي الحركات الأخرى')
    expected = fields.Float(compute='_compute_period', string='الرصيد المتوقع وفق الحركات')
    variance = fields.Float(compute='_compute_period', string='المقاس ناقص المتوقع')
    review_count = fields.Integer(compute='_compute_period', string='حركات تتطلب التصنيف أو الاعتماد')

    @api.constrains('binding_id', 'opening_id', 'closing_id')
    def _validate_period(self):
        authorize_stock(self.env)
        for row in self:
            row.binding_id.check_access('read')
            row.binding_id._validate_native_scope()
            readings = row.opening_id | row.closing_id
            readings.check_access('read')
            if any(r.tank_id != row.binding_id.tank_id or r.uom_id != row.unit_id for r in readings):
                raise ValidationError(_('اختر قراءتين لنفس الخزان وبوحدة واحدة.'))
            if row.opening_at >= row.closing_at:
                raise ValidationError(_('يجب أن تسبق قراءة البداية قراءة النهاية.'))
            if readings.search_count([('correction_of_id', 'in', readings.ids)], limit=1):
                raise ValidationError(_('استخدم أحدث تصحيح للقراءة.'))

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
                        raise ValidationError(_('وحدة الحركة غير متوافقة مع وحدة الخزان.'))
                    qty = line.product_uom_id._compute_quantity(line.quantity, row.unit_id, round=False)
                    if not math.isfinite(qty) or qty < 0:
                        raise ValidationError(_('راجع كمية حركة الوقود.'))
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
        return {'type': 'ir.actions.act_window', 'name': _('تفاصيل حركات الوقود'),
                'res_model': 'stock.move.line', 'view_mode': 'list,form',
                'domain': [('id', 'in', self._lines().ids)], 'context': {'create': False}}


class ConsumptionRule(models.Model):
    _name = 'mg.bunker.consumption.rule'
    _description = 'إصدار تصنيف استهلاك الوقود'
    _order = 'effective_at desc'
    _rec_name = 'reference'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='ربط الخزان', required=True,
                                 check_company=True, ondelete='restrict', index=True)
    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)
    effective_at = fields.Datetime(string='بدء النفاذ', required=True)
    destination_id = fields.Many2one('stock.location', string='وجهة الاستهلاك', check_company=True,
                                     domain=[('usage', '=', 'production')], ondelete='restrict')
    reference = fields.Char(string='مرجع سياسة التصنيف', required=True)
    _unique_start = models.Constraint('UNIQUE(binding_id, effective_at)', 'يوجد إصدار للخزان في هذا التوقيت.')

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
                    raise ValidationError(_('اختر موقع استهلاك إنتاجيًا تابعًا لشركة الخزان.'))
            if not rule.reference.strip():
                raise ValidationError(_('أدخل مرجع السياسة.'))
        return rules

    def write(self, vals):
        raise ValidationError(_('أضف إصدارًا جديدًا لتغيير التصنيف.'))

    def unlink(self):
        raise ValidationError(_('لا يمكن حذف إصدار التصنيف.'))
