from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class BunkerTankHistory(models.Model):
    _inherit = 'mg.bunker.tank'

    book_history_from = fields.Datetime(
        string='بداية سجل المخزون الموثّق', tracking=True, copy=False,
        groups='stock.group_stock_user',
        help='لا يُحسب رصيد تاريخي قبل التاريخ الذي يثبت عنده اكتمال سجل المخزون لهذا الموقع والخزان.',
    )

    def _check_book_history_authority(self):
        for group in ('stock.group_stock_manager', 'mg_logistics_core.group_logistics_manager'):
            if not self.env.user.has_group(group):
                raise AccessError(_('يلزم دور مدير المخزون ومدير اللوجستيات لاعتماد بداية السجل.'))

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_book_history_from' in self.env.context or any('book_history_from' in vals for vals in vals_list):
            self._check_book_history_authority()
        return super().create(vals_list)

    def write(self, vals):
        if 'book_history_from' in vals:
            self._check_book_history_authority()
        return super().write(vals)

    @api.constrains('book_history_from', 'inventory_location_id')
    def _check_book_history_from(self):
        for tank in self.filtered('book_history_from'):
            if not tank._inventory_binding_valid() or tank.book_history_from > fields.Datetime.now():
                raise ValidationError(_('اختر موقع مخزون صالحًا وتاريخ بداية موثقًا غير مستقبلي.'))


class BunkerReadingComparison(models.Model):
    _inherit = 'mg.bunker.reading'

    corrected_by_stock_ids = fields.One2many(
        'mg.bunker.reading', 'correction_of_id', string='التصحيحات', groups='stock.group_stock_user',
    )
    stock_comparison_state = fields.Selection([
        ('pending', 'يتعذر الاحتساب: تحقق من ربط الموقع وبداية سجله'),
        ('future', 'وقت القياس في المستقبل'),
        ('obsolete', 'قراءة سابقة لها تصحيح؛ لا تُعدّ مرة ثانية'),
        ('available', 'مقارنة متاحة'),
    ], compute='_compute_stock_comparison', string='حالة المقارنة', groups='stock.group_stock_user', compute_sudo=False)
    book_quantity_at_observation = fields.Float(
        string='الرصيد الدفتري عند القياس', compute='_compute_stock_comparison',
        groups='stock.group_stock_user', compute_sudo=False,
    )
    observation_variance = fields.Float(
        string='الفرق: المقاس ناقص الدفتري', compute='_compute_stock_comparison',
        groups='stock.group_stock_user', compute_sudo=False,
    )

    stock_review_indicator = fields.Selection([
        ('matched', 'مطابق ضمن دقة الوحدة'),
        ('short', 'نقص يحتاج مراجعة تشغيلية'),
        ('over', 'زيادة تحتاج مراجعة تشغيلية'),
    ], compute='_compute_stock_comparison', string='مؤشر المراجعة التشغيلية',
       groups='stock.group_stock_user', compute_sudo=False)

    @api.depends('tank_id', 'tank_id.book_history_from', 'tank_id.inventory_location_id',
                 'observed_at', 'quantity', 'uom_id.rounding', 'corrected_by_stock_ids')
    @api.depends_context('uid', 'company')
    def _compute_stock_comparison(self):
        now = fields.Datetime.now()
        for reading in self:
            reading.book_quantity_at_observation = 0.0
            reading.observation_variance = 0.0
            reading.stock_comparison_state = 'pending'
            reading.stock_review_indicator = False
            if not reading.observed_at:
                continue
            if reading.observed_at > now:
                reading.stock_comparison_state = 'future'
                continue
            if reading.corrected_by_stock_ids:
                reading.stock_comparison_state = 'obsolete'
                continue
            tank = reading.tank_id
            if (not tank or not tank.book_history_from or reading.observed_at < tank.book_history_from
                    or not tank._inventory_binding_valid() or tank.company_id not in self.env.companies):
                continue
            # Odoo's stock engine reverses completed movements after the cutoff, using
            # detailed move lines for exact locations. No draft or local reconciliation postings.
            product = tank.product_id.with_context({
                'allowed_company_ids': [tank.company_id.id],
                'location': tank.inventory_location_id.id,
                'strict': True, 'to_date': reading.observed_at,
            })
            native_quantity = product._compute_quantities_dict(
                lot_id=False, owner_id=False, package_id=False, to_date=reading.observed_at,
            )[product.id]['qty_available']
            book = product.uom_id._compute_quantity(native_quantity, reading.uom_id, round=False)
            reading.book_quantity_at_observation = book
            reading.observation_variance = reading.quantity - book
            reading.stock_comparison_state = 'available'
            # Display triage, not a stock adjustment threshold or an approval.
            variance = reading.observation_variance
            if fields.Float.is_zero(variance, precision_rounding=reading.uom_id.rounding):
                reading.stock_review_indicator = 'matched'
            else:
                reading.stock_review_indicator = 'short' if variance < 0 else 'over'
