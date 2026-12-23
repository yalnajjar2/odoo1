import math
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, UserError, ValidationError


def authorize_stock(env):
    if not env.user.has_group('mg_maritime_security.group_fleet_wide'):
        raise AccessError(_('مقارنة مخزون الوقود تتطلب صلاحية الإشراف على الأسطول.'))
    # No new native stock role is granted and no quantity is read elevated.
    if not env.user.has_group('stock.group_stock_user'):
        raise AccessError(_('تتطلب المقارنة دور مستخدم المخزون القياسي بصورة مستقلة.'))
    env['stock.quant'].check_access('read')


class StockBinding(models.Model):
    _name = 'mg.bunker.stock.binding'
    _description = 'ربط خزان الوقود بموقع المخزون القياسي'
    _rec_name = 'tank_id'
    _check_company_auto = True

    tank_id = fields.Many2one('mg.bunker.tank', string='الخزان', required=True, ondelete='restrict', check_company=True)
    location_id = fields.Many2one('stock.location', string='موقع المخزون المخصص', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='tank_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='tank_id.vessel_id', store=True, index=True)
    _tank_unique = models.Constraint('UNIQUE(tank_id)', 'الخزان مرتبط بموقع مخزون بالفعل.')
    _location_unique = models.Constraint('UNIQUE(location_id)', 'موقع المخزون مخصص لخزان آخر بالفعل.')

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
                raise ValidationError(_('خصص موقعًا فرعيًا مستقلًا ضمن مخزون السفينة.'))
            if location.usage != 'internal' or location.company_id != vessel.company_id:
                raise ValidationError(_('يجب أن يكون الموقع داخليًا ومملوكًا لشركة السفينة.'))
            if self.env['stock.location'].with_context(active_test=False).search_count([('location_id', '=', location.id)], limit=1):
                raise ValidationError(_('المقارنة تتطلب موقع خزان نهائيًا دون مواقع فرعية.'))
            if not binding.tank_id.product_id.is_storable:
                raise ValidationError(_('منتج الوقود يجب أن يكون قابلًا لتتبع المخزون القياسي.'))

    @api.model_create_multi
    def create(self, vals_list):
        authorize_stock(self.env)
        if any(set(v) - {'tank_id', 'location_id'} for v in vals_list):
            raise AccessError(_('أدخل الخزان والموقع فقط؛ الشركة والسفينة مشتقتان من المصدر.'))
        if any('default_' + f in self.env.context for f in ('company_id', 'vessel_id')):
            raise AccessError(_('لا يسمح بتزوير مصدر ربط المخزون عبر السياق.'))
        records = super().create(vals_list)
        records._validate_native_scope()
        return records

    def write(self, vals):
        raise UserError(_('ربط المخزون ثابت للمحافظة على مصدر المقارنات.'))

    def unlink(self):
        raise UserError(_('لا يمكن حذف ربط الخزان بالمخزون.'))


class StockComparison(models.Model):
    _name = 'mg.bunker.stock.comparison'
    _description = 'مقارنة قراءة الوقود بالمخزون القياسي'
    _rec_name = 'reading_id'
    _order = 'id desc'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='ربط الموقع', required=True, ondelete='restrict', check_company=True)
    reading_id = fields.Many2one('mg.bunker.reading', string='القراءة الميدانية', required=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='binding_id.vessel_id', store=True, index=True)
    compared_at = fields.Datetime(string='وقت تسجيل مقارنة لقطة المعاملة', required=True, readonly=True)
    observed_at = fields.Datetime(string='وقت القياس الفعلي', required=True, readonly=True)
    actor_id = fields.Many2one('res.users', string='منفذ المقارنة', required=True, readonly=True, ondelete='restrict')
    observed_quantity = fields.Float(string='الكمية المقاسة', readonly=True)
    owned_quantity = fields.Float(string='مخزون الشركة وقت المقارنة', readonly=True)
    consigned_quantity = fields.Float(string='مخزون الأطراف الأخرى وقت المقارنة', readonly=True)
    variance = fields.Float(string='فرق القياس عن إجمالي المخزون وقت المقارنة', readonly=True)
    uom_id = fields.Many2one('uom.uom', string='وحدة الكتلة', readonly=True, required=True, ondelete='restrict')
    reason = fields.Text(string='غرض المقارنة', required=True, readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('أنشئ المقارنة بإجراء الخادم؛ لا تدخل أرصدة مخزون يدويًا.'))

    @api.model
    def capture(self, binding_id, reading_id, reason):
        self.check_access('create')
        authorize_stock(self.env)
        if any('default_' + field in self.env.context for field in ('company_id', 'vessel_id', 'owned_quantity', 'consigned_quantity', 'observed_quantity', 'variance', 'compared_at', 'actor_id', 'uom_id', 'observed_at')):
            raise AccessError(_('لا يسمح بتزوير أرصدة المقارنة أو مصدرها عبر السياق.'))
        binding = self.env['mg.bunker.stock.binding'].browse(binding_id).exists()
        reading = self.env['mg.bunker.reading'].browse(reading_id).exists()
        binding.check_access('read'); reading.check_access('read')
        if not binding or not reading or reading.tank_id != binding.tank_id:
            raise ValidationError(_('حدد ربطًا وقراءة للخزان نفسه.'))
        if not isinstance(reason, str) or not reason.strip():
            raise ValidationError(_('وثق غرض المقارنة.'))
        binding._validate_native_scope()
        tank = binding.tank_id
        product = tank.product_id
        if not product.uom_id._has_common_reference(reading.uom_id):
            raise ValidationError(_('وحدات كتلة الوقود غير متوافقة.'))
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
            raise ValidationError(_('المخزون القياسي يحتوي كمية غير محددة؛ راجع بيانات المصدر.'))
        row = super().create({'binding_id': binding.id, 'reading_id': reading.id,
            'company_id': binding.company_id.id, 'vessel_id': binding.vessel_id.id,
            'compared_at': fields.Datetime.now(), 'observed_at': reading.observed_at,
            'actor_id': self.env.uid, 'observed_quantity': reading.quantity,
            'owned_quantity': owned, 'consigned_quantity': consigned,
            'variance': reading.quantity-owned-consigned, 'uom_id': reading.uom_id.id,
            'reason': reason.strip()})
        return row.id

    def write(self, vals):
        raise UserError(_('المقارنة محفوظة؛ أنشئ مقارنة جديدة بدل تعديل المصدر.'))

    def unlink(self):
        raise UserError(_('لا يمكن حذف المقارنات المحفوظة.'))


class ComparisonWizard(models.TransientModel):
    _name = 'mg.bunker.comparison.wizard'
    _description = 'إعداد مقارنة الوقود بالمخزون'
    _check_company_auto = True

    binding_id = fields.Many2one('mg.bunker.stock.binding', string='ربط الخزان بالمخزون', required=True, check_company=True)
    reading_id = fields.Many2one('mg.bunker.reading', string='القراءة الميدانية', required=True, check_company=True)
    reason = fields.Text(string='غرض المقارنة', required=True)

    company_id = fields.Many2one(related='binding_id.company_id', store=True, index=True)

    def _validate_sources(self):
        authorize_stock(self.env)
        for wizard in self:
            wizard.binding_id.check_access('read')
            wizard.reading_id.check_access('read')
            if wizard.binding_id.tank_id != wizard.reading_id.tank_id:
                raise ValidationError(_('حدد الربط والقراءة للخزان نفسه.'))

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
