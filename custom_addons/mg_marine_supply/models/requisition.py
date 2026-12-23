import math
from odoo import api, fields, models, Command, _
from odoo.exceptions import AccessError, ValidationError


class Supply(models.Model):
    _name = 'mg.marine.requisition'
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
