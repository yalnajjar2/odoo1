from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_round


class RoadPricingRule(models.Model):
    _name = 'mg.road.pricing.rule.review'
    _description = 'قاعدة تسعير تجريبية للنقل البري'
    _check_company_auto = True

    name = fields.Char(string='مرجع القاعدة التجريبية', required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    currency_id = fields.Many2one('res.currency', string='عملة العرض', required=True)
    active = fields.Boolean(default=True)
    origin_id = fields.Many2one('res.country.state', string='منطقة التحميل', required=True)
    destination_id = fields.Many2one('res.country.state', string='منطقة التسليم', required=True)
    customer_id = fields.Many2one('res.partner', string='عميل التعاقد', check_company=True)
    valid_from = fields.Date(string='أول يوم سريان', required=True)
    valid_until = fields.Date(string='آخر يوم سريان', required=True)
    method = fields.Selection([
        ('fixed', 'مبلغ ثابت للرحلة'), ('distance', 'أساس ثابت + معدل كيلومتر'),
        ('cost_margin', 'تكلفة مع هامش من سعر البيع'),
    ], string='أساس التسعير', required=True)
    fixed_amount = fields.Monetary(string='المبلغ الثابت')
    km_rate = fields.Monetary(string='معدل كيلومتر القيادة')
    target_margin_pct = fields.Float(string='الهامش المستهدف من سعر البيع (%)')
    floor_margin_pct = fields.Float(string='أدنى هامش من سعر البيع (%)')
    min_amount = fields.Monetary(string='الحد الأدنى لأجرة الرحلة')

    @api.constrains('valid_from', 'valid_until', 'method', 'fixed_amount', 'km_rate',
                    'target_margin_pct', 'floor_margin_pct', 'min_amount', 'customer_id')
    def _check_values(self):
        for rec in self:
            numbers = (rec.fixed_amount, rec.km_rate, rec.min_amount,
                       rec.target_margin_pct, rec.floor_margin_pct)
            if (rec.valid_from > rec.valid_until or any(not isfinite(n) or n < 0 for n in numbers)
                    or max(rec.target_margin_pct, rec.floor_margin_pct) >= 100):
                raise ValidationError(_('تاريخ السريان أو مبالغ القاعدة أو نسب الهامش غير صالحة.'))
            if rec.customer_id and rec.customer_id != rec.customer_id.commercial_partner_id:
                raise ValidationError(_('اختر الحساب التجاري الرئيسي للعميل، لا عنوان التسليم الفرعي.'))
            invalid = (
                rec.method == 'fixed' and (rec.fixed_amount <= 0 or rec.km_rate or rec.target_margin_pct)
                or rec.method == 'distance' and (rec.km_rate <= 0 or rec.target_margin_pct)
                or rec.method == 'cost_margin' and (
                    rec.fixed_amount or rec.km_rate or rec.target_margin_pct < rec.floor_margin_pct)
            )
            if invalid:
                raise ValidationError(_('مدخلات القاعدة لا تتفق مع أساس التسعير المحدد.'))


class RoadPricingSimulation(models.TransientModel):
    _name = 'mg.road.pricing.simulation'
    _description = 'محاكاة سعر رحلة مجمّعة، لا تستخدم للفوترة'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company)
    currency_id = fields.Many2one('res.currency', string='عملة جميع المدخلات', required=True)
    customer_id = fields.Many2one('res.partner', string='العميل', check_company=True)
    origin_id = fields.Many2one('res.country.state', string='منطقة التحميل', required=True)
    destination_id = fields.Many2one('res.country.state', string='منطقة التسليم', required=True)
    price_date = fields.Date(string='تاريخ اختبار السريان', required=True)
    road_km = fields.Float(string='مسافة الطريق الكلية المفترضة للاختبار')
    cost_known = fields.Boolean(string='تتوفر تكلفة رحلة للاختبار')
    trip_cost = fields.Monetary(string='تكلفة الرحلة، بالعملة نفسها')
    other_service_amount = fields.Monetary(string='إضافات بيع موثقة ضمن سيناريو الاختبار')
    result_rule_id = fields.Many2one('mg.road.pricing.rule.review', string='القاعدة المطابقة', readonly=True,
                                     copy=False, check_company=True)
    result_base = fields.Monetary(string='أجرة النقل الأساسية', readonly=True, copy=False)
    result_amount = fields.Monetary(string='إجمالي العرض قبل الضريبة', readonly=True, copy=False)
    result_floor = fields.Monetary(string='أدنى سعر مسموح به في السيناريو', readonly=True, copy=False)
    result_state = fields.Selection([
        ('uncomputed', 'لم يُحتسب'), ('pass', 'اجتاز حدّ السياسة التجريبية'),
        ('review', 'أقل من الحد؛ يحتاج مراجعة ولا يعتمد'),
    ], default='uncomputed', required=True, string='نتيجة المحاكاة', readonly=True, copy=False)

    _OUTPUTS = {'result_rule_id', 'result_base', 'result_amount', 'result_floor', 'result_state'}

    @api.model_create_multi
    def create(self, vals_list):
        if (any(self._OUTPUTS & v.keys() for v in vals_list)
                or any('default_' + f in self.env.context for f in self._OUTPUTS)):
            raise AccessError(_('نتيجة المحاكاة تُسجل من إجراء الاحتساب فقط.'))
        return super().create(vals_list)

    def write(self, vals):
        if self._OUTPUTS & vals.keys():
            raise AccessError(_('لا يمكن تعديل نتيجة المحاكاة مباشرة.'))
        if vals:
            vals = dict(vals, result_state='uncomputed', result_rule_id=False, result_base=0,
                        result_amount=0, result_floor=0)
        return super().write(vals)

    def _mg_select_rule(self):
        self.ensure_one()
        rule_model = self.env['mg.road.pricing.rule.review']
        criteria = [
            ('company_id', '=', self.company_id.id), ('currency_id', '=', self.currency_id.id),
            ('origin_id', '=', self.origin_id.id), ('destination_id', '=', self.destination_id.id),
            ('valid_from', '<=', self.price_date), ('valid_until', '>=', self.price_date),
        ]
        matched = rule_model.browse()
        if self.customer_id:
            matched = rule_model.search(
                criteria + [('customer_id', '=', self.customer_id.commercial_partner_id.id)], limit=2)
        if not matched:
            matched = rule_model.search(criteria + [('customer_id', '=', False)], limit=2)
        if len(matched) != 1:
            raise UserError(_('لا توجد قاعدة سارية مطابقة، أو توجد قواعد متعارضة في مستوى الأولوية نفسه.'))
        return matched

    def action_simulate(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('المحاكاة من صلاحيات إدارة النقل.'))
        if self.company_id not in self.env.companies:
            raise AccessError(_('لا يمكنك تسعير رحلة خارج الشركات المسموح بها.'))
        if any(not isfinite(n) or n < 0 for n in (self.road_km, self.trip_cost, self.other_service_amount)):
            raise UserError(_('لا تستخدم تكلفة أو مسافة أو رسومًا سالبة أو غير رقمية.'))
        if bool(self.trip_cost) != bool(self.cost_known):
            raise UserError(_('عند توفر تكلفة اختبار، أثبت مبلغًا موجبًا بالعملة نفسها.'))
        rule = self._mg_select_rule()
        if (rule.floor_margin_pct or rule.method == 'cost_margin') and not self.cost_known:
            raise UserError(_('أدخل تكلفة رحلة قابلة للتحقق لاختبار الهامش.'))
        rounding = self.currency_id.rounding

        def up(amount):
            if not isfinite(amount):
                raise UserError(_('تعذر حساب قيمة مالية من هذه المدخلات.'))
            return float_round(amount, precision_rounding=rounding, rounding_method='UP')

        if rule.method == 'fixed':
            base = rule.fixed_amount
        elif rule.method == 'distance':
            if self.road_km <= 0:
                raise UserError(_('أساس الكيلومتر يتطلب مسافة طريق موجبة للرحلة المجمّعة.'))
            base = rule.fixed_amount + self.road_km * rule.km_rate
        else:
            base = up(self.trip_cost / (1 - rule.target_margin_pct / 100))
        cost_floor = up(self.trip_cost / (1 - rule.floor_margin_pct / 100)) if self.cost_known else 0
        floor = up(max(rule.min_amount, cost_floor))
        if not isfinite(base + self.other_service_amount):
            raise UserError(_('تعذر احتساب قيمة العرض من المدخلات.'))
        base = self.currency_id.round(base)
        total = self.currency_id.round(base + self.other_service_amount)
        state = 'review' if self.currency_id.compare_amounts(total, floor) < 0 else 'pass'
        super(RoadPricingSimulation, self).write({
            'result_rule_id': rule.id, 'result_base': base, 'result_amount': total,
            'result_floor': floor, 'result_state': state,
        })
        return {'type': 'ir.actions.act_window', 'res_model': self._name, 'view_mode': 'form',
                'res_id': self.id, 'target': 'new', 'name': _('محاكاة سعر رحلة واحدة')}


class FarePricingComparison(models.Model):
    _inherit = 'mg.road.trip.fare'

    def action_open_pricing_review(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('المحاكاة من صلاحيات إدارة النقل.'))
        orders = self.order_ids
        orders.check_access('read')
        if self.state == 'cancelled' or not orders or any(
            not row.mg_predeparture_source or not row.mg_origin_zone_id or not row.mg_destination_zone_id
            or not row.partner_id or not row.currency_id or row.company_id != self.company_id
            for row in orders
        ):
            raise UserError(_('المقارنة تتطلب أذون تجهيز صحيحة بعناوين وعمليات محددة.'))
        zones_from = orders.mg_origin_zone_id
        zones_to = orders.mg_destination_zone_id
        currency = orders.currency_id
        customer = orders.partner_id.commercial_partner_id
        if any(len(group) != 1 for group in (zones_from, zones_to, currency, customer)):
            raise UserError(_('لا تجمع تعرفة لعملاء أو عملات أو نطاقات متعددة. راجع مسودة العرض الخاص.'))
        return {'type': 'ir.actions.act_window', 'name': _('مقارنة سياسة التسعير'),
                'res_model': 'mg.road.pricing.simulation', 'view_mode': 'form', 'target': 'new',
                'context': {'default_company_id': self.company_id.id, 'default_currency_id': currency.id,
                            'default_customer_id': customer.id, 'default_origin_id': zones_from.id,
                            'default_destination_id': zones_to.id, 'default_price_date': self.rate_date}}
