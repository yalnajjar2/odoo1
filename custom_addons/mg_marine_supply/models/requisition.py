import math
from contextvars import ContextVar
from odoo import api, fields, models, Command, _
from odoo.exceptions import AccessError, ValidationError


_native = ContextVar("marine_native_confirmation", default=None)


class Supply(models.Model):
    _name = 'mg.marine.requisition'
    _inherit = ['mail.thread']
    _description = 'طلب إمداد بحري'
    _check_company_auto = True
    _order = 'required_at, id'

    name = fields.Char(string='مرجع الطلب', required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda self: self.env.company, index=True)
    vessel_id = fields.Many2one('mg.vessel', string='السفينة', required=True, ondelete='restrict', check_company=True, index=True)
    port_id = fields.Many2one('mg.location', string='ميناء التسليم', required=True, ondelete='restrict', check_company=True)
    product_id = fields.Many2one('product.product', string='الصنف', required=True, ondelete='restrict', check_company=True)
    quantity = fields.Float(string='الكمية', required=True)
    unit_id = fields.Many2one(related='product_id.uom_id', string='الوحدة')
    required_at = fields.Datetime(string='موعد التسليم المطلوب', required=True)
    vendor_ids = fields.Many2many('res.partner', string='الموردون المرشحون', check_company=True)
    order_ids = fields.One2many('purchase.order', 'mg_supply_id', string='عروض الأسعار', readonly=True, copy=False)
    _unique_ref = models.Constraint('UNIQUE(company_id, name)', 'مرجع الطلب مستخدم في الشركة.')

    winner_id = fields.Many2one('purchase.order', string='العرض المختار', readonly=True,
                                copy=False, ondelete='restrict', check_company=True)
    reviewer_id = fields.Many2one('res.users', string='مدير الاختيار', readonly=True, copy=False)
    reviewed_at = fields.Datetime(string='تاريخ الاختيار', readonly=True, copy=False)
    decision = fields.Text(string='مبرر الاختيار', readonly=True, copy=False)
    snapshot = fields.Json(readonly=True, copy=False)

    def _review(self, order=None):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('purchase.group_purchase_manager'):
            raise AccessError(_('اختيار المورد يتطلب مدير مشتريات.'))
        self.lock_for_update()
        if self.create_uid == self.env.user:
            raise AccessError(_('لا يجوز لمنشئ الطلب اعتماد الاختيار.'))
        if order:
            order.check_access('write')
            if order.create_uid == self.env.user:
                raise AccessError(_('لا يجوز لمنشئ العرض اعتماد اختياره.'))
            self._validate_sources()
            if self.winner_id or order.mg_supply_id != self or order.state not in ('draft', 'sent'):
                raise ValidationError(_('راجع حالة العرض واسحب أي اختيار سابق أولًا.'))
            if not (order.mg_reason or '').strip():
                raise ValidationError(_('وثّق مبرر اختيار المورد.'))
            values = dict(winner_id=order.id, reviewer_id=self.env.uid,
                          reviewed_at=fields.Datetime.now(), decision=order.mg_reason,
                          snapshot=order._commercial_terms())
        else:
            if not self.winner_id or self.winner_id.state not in ('draft', 'sent', 'cancel'):
                raise ValidationError(_('يتطلب سحب الاختيار عرضًا غير مؤكد أو ملغى.'))
            values = dict(winner_id=False, reviewer_id=False, reviewed_at=False,
                          decision=False, snapshot=False)
        selected = order or self.winner_id
        note = _('اختيار العرض %s للمورد %s بقيمة %s %s. المبرر: %s',
                 selected.name, selected.partner_id.display_name, selected.amount_total,
                 selected.currency_id.name, selected.mg_reason) if order else _(
                     'سُحب اختيار العرض %s للمورد %s.', selected.name, selected.partner_id.display_name)
        super().write(values)
        self.message_post(body=note, subtype_xmlid='mail.mt_note')

    def action_revoke(self):
        self._review()
        return True

    def _touch_quotes(self):
        super().write({'write_date': fields.Datetime.now()})

    def _validate_sources(self):
        for row in self:
            for source in (row.vessel_id, row.port_id, row.product_id, row.vendor_ids):
                source.check_access('read')
            if not row.name.strip() or not math.isfinite(row.quantity) or row.quantity <= 0:
                raise ValidationError(_('أدخل مرجعًا وكمية موجبة.'))
            if row.port_id.kind != 'port' or not row.port_id.active or not row.product_id.purchase_ok:
                raise ValidationError(_('حدد ميناءً نشطًا وصنفًا متاحًا للشراء.'))
            if not row.vendor_ids or any(not v.active for v in row.vendor_ids.with_context(active_test=False)):
                raise ValidationError(_('اختر موردًا نشطًا على الأقل.'))

    @api.model_create_multi
    def create(self, vals_list):
        protected = {'winner_id', 'reviewer_id', 'reviewed_at', 'decision', 'snapshot'}
        if any(protected.intersection(v) for v in vals_list) or any(
                'default_' + key in self.env.context for key in protected):
            raise AccessError(_('لا يمكن إدخال قرار اختيار جاهز.'))
        if any('order_ids' in v for v in vals_list) or self.env.context.get('default_order_ids'):
            raise AccessError(_('لا يمكن إرفاق عروض خارجية مباشرة.'))
        rows = super().create(vals_list)
        rows._validate_sources()
        return rows

    def write(self, vals):
        raise ValidationError(_('طلب الإمداد محفوظ. سجّل طلبًا جديدًا عند تغيير المواصفات.'))

    def action_quotes(self):
        self.ensure_one()
        self.check_access('read')
        self.lock_for_update()
        self._validate_sources()
        orders = self.env['purchase.order'].with_context(
            {k: v for k, v in self.env.context.items() if not k.startswith('default_')}).with_company(self.company_id)
        orders.check_access('create')
        existing = orders.search([('mg_supply_id', '=', self.id)])
        if not existing:
            super().write({'write_date': fields.Datetime.now()})
            for vendor in self.vendor_ids:
                order = orders.create({
                    'partner_id': vendor.id, 'company_id': self.company_id.id,
                    'origin': self.name,
                    'order_line': [Command.create({
                        'product_id': self.product_id.id, 'product_qty': self.quantity,
                        'product_uom_id': self.unit_id.id, 'date_planned': self.required_at,
                    })],
                })
                if order.order_line.date_planned != self.required_at:
                    order.order_line.date_planned = self.required_at
                order._bind_supply(self)
                existing |= order
        if set(existing.partner_id.ids) != set(self.vendor_ids.ids):
            raise AccessError(_('تعذرت مطابقة كل عروض الموردين. راجع صلاحيات الشراء.'))
        return {'type': 'ir.actions.act_window', 'name': _('عروض أسعار الإمداد'),
                'res_model': 'purchase.order', 'view_mode': 'list,form',
                'domain': [('id', 'in', sorted(existing.ids))], 'context': {'create': False}}


class Purchase(models.Model):
    _inherit = 'purchase.order'

    mg_supply_id = fields.Many2one('mg.marine.requisition', string='طلب الإمداد البحري',
                                   copy=False, readonly=True, index=True, ondelete='restrict')
    mg_reason = fields.Text(string='مبرر اختيار المورد', copy=False, tracking=True)

    def _commercial_terms(self):
        self.ensure_one()
        req = self.mg_supply_id
        lines = self.order_line.filtered(lambda l: not l.display_type)
        if (len(lines) != 1 or lines.product_id != req.product_id or lines.product_uom_id != req.unit_id
                or lines.product_qty != req.quantity or not math.isfinite(self.amount_total)
                or self.amount_total <= 0):
            raise ValidationError(_('راجع مطابقة الصنف والكمية والوحدة وتحقق من القيمة الموجبة للعرض.'))
        return [self.partner_id.id, self.company_id.id, self.currency_id.id, self.payment_term_id.id,
                self.incoterm_id.id, self.picking_type_id.id, self.amount_total, lines.product_id.id,
                lines.product_qty, lines.product_uom_id.id, lines.price_unit, lines.discount,
                sorted(lines.tax_ids.ids), fields.Datetime.to_string(lines.date_planned), lines.name]

    def action_mg_select(self):
        self.ensure_one()
        self.check_access('write')
        self.mg_supply_id._review(self)
        return True

    def _guard_terms(self):
        for order in self.filtered('mg_supply_id'):
            source = order.mg_supply_id
            source.check_access('write')
            source.lock_for_update()
            if source.winner_id == order:
                raise ValidationError(_('اسحب الاختيار قبل تغيير العرض المعتمد.'))
            # Serialize line edits with concurrent procurement decisions.
            source._touch_quotes()

    def _check_selection(self):
        for order in self.filtered('mg_supply_id'):
            source = order.mg_supply_id
            source.check_access('read')
            source.lock_for_update()
            if source.winner_id != order or source.snapshot != order._commercial_terms():
                raise ValidationError(_('يتطلب التأكيد عرضًا مختارًا مطابقًا لشروط الاختيار.'))
            source._touch_quotes()

    def button_cancel(self):
        token = _native.set(self)
        try:
            return super().button_cancel()
        finally:
            _native.reset(token)

    def button_confirm(self):
        self._check_selection()
        token = _native.set(self)
        try:
            return super().button_confirm()
        finally:
            _native.reset(token)

    def button_approve(self, force=False):
        self._check_selection()
        token = _native.set(self)
        try:
            return super().button_approve(force=force)
        finally:
            _native.reset(token)

    _one_quote = models.Constraint('UNIQUE(mg_supply_id, partner_id)', 'يوجد عرض لهذا المورد والطلب.')

    @api.model_create_multi
    def create(self, vals_list):
        if any(v.get('mg_supply_id') for v in vals_list) or self.env.context.get('default_mg_supply_id'):
            raise AccessError(_('أنشئ العروض من طلب الإمداد.'))
        return super().create(vals_list)

    def _bind_supply(self, source):
        self.ensure_one()
        if self.company_id != source.company_id or self.partner_id not in source.vendor_ids or self.state != 'draft':
            raise ValidationError(_('تحقق من شركة العرض والمورد وحالة المسودة.'))
        super().write({'mg_supply_id': source.id})

    def write(self, vals):
        if {'order_line', 'currency_id', 'payment_term_id', 'incoterm_id', 'picking_type_id',
            'mg_reason', 'date_planned', 'dest_address_id', 'fiscal_position_id'} & vals.keys():
            self._guard_terms()
        if vals.get('state') == 'cancel' and self.filtered('mg_supply_id'):
            native = _native.get()
            if not native or self.env.cr != native.env.cr or self - native:
                raise AccessError(_('استخدم إجراء الإلغاء القياسي.'))
        if 'state' in vals and vals['state'] not in ('purchase', 'to approve', 'cancel'):
            if any(o.mg_supply_id and o.state in ('purchase', 'to approve') for o in self):
                raise ValidationError(_('استخدم إلغاء الشراء قبل إعادة العرض إلى مسودة.'))
        if vals.get('state') in ('purchase', 'to approve') and self.filtered('mg_supply_id'):
            native = _native.get()
            if not native or self.env.cr != native.env.cr or self - native:
                raise AccessError(_('استخدم إجراءات الشراء القياسية لتأكيد العرض المختار.'))
            self._check_selection()
        if 'mg_supply_id' in vals:
            raise AccessError(_('لا يمكن تغيير مرجع الإمداد.'))
        if {'partner_id', 'company_id'} & vals.keys():
            for row in self.filtered('mg_supply_id'):
                if (vals.get('company_id', row.company_id.id) != row.company_id.id or
                        vals.get('partner_id', row.partner_id.id) != row.partner_id.id):
                    raise ValidationError(_('لا يمكن تغيير مورد العرض البحري أو شركته.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_quotes(self):
        if self.filtered('mg_supply_id'):
            raise ValidationError(_('ألغِ العرض البحري بدل حذفه.'))


class Attachment(models.Model):
    _inherit = 'ir.attachment'

    @api.model
    def _mg_maritime_models(self):
        return super()._mg_maritime_models() | {'mg.marine.requisition'}


class PurchaseLine(models.Model):
    _inherit = 'purchase.order.line'

    @api.model_create_multi
    def create(self, vals_list):
        rows = super().create(vals_list)
        rows.order_id._guard_terms()
        return rows

    def write(self, vals):
        if {'order_id', 'product_id', 'product_uom_id', 'product_qty', 'price_unit',
            'discount', 'tax_ids', 'date_planned', 'name', 'display_type'} & vals.keys():
            self.order_id._guard_terms()
            if vals.get('order_id'):
                self.env['purchase.order'].browse(vals['order_id'])._guard_terms()
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _guard_marine_delete(self):
        self.order_id._guard_terms()
