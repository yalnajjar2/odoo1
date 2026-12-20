from odoo import _, api, fields, models
from odoo.fields import Domain
from odoo.exceptions import AccessError, ValidationError


class EquipmentRunningReading(models.Model):
    _name = 'mg.pms.meter.reading'
    _description = 'قراءة عداد تشغيل معدة بحرية'
    _order = 'measured_at desc, id desc'
    _check_company_auto = True

    equipment_id = fields.Many2one('maintenance.equipment', string='المعدة', required=True,
                                   index=True, check_company=True, ondelete='restrict')
    vessel_id = fields.Many2one('mg.vessel', string='السفينة', readonly=True, required=True,
                                check_company=True, ondelete='restrict')
    company_id = fields.Many2one('res.company', string='الشركة', readonly=True, required=True)
    measured_at = fields.Datetime(string='وقت قراءة العداد', required=True)
    meter_minutes = fields.Integer(string='الدقائق التراكمية', required=True)
    hours_display = fields.Float(string='الساعات التراكمية', compute='_compute_hours_display', digits=(16, 2))
    source_reference = fields.Char(string='مرجع سجل العداد', required=True)
    reference_key = fields.Char(required=True, readonly=True)

    _meter_nonnegative = models.Constraint('CHECK(meter_minutes >= 0)', 'Counter minutes cannot be negative.')
    _date_unique = models.Constraint('UNIQUE(equipment_id, measured_at)', 'A reading already exists at this time.')
    _source_unique = models.Constraint('UNIQUE(equipment_id, reference_key)', 'This reference has already been used.')

    @api.model
    def _search(self, domain, *args, **kwargs):
        if not self.env.su:
            visible = self.env['maintenance.equipment'].with_context(active_test=False)._search([])
            domain = Domain(domain) & Domain('equipment_id', 'in', visible)
        return super()._search(domain, *args, **kwargs)

    def _check_access(self, operation):
        denied = super()._check_access(operation)
        if denied:
            return denied
        if self and operation in ('read', 'create'):
            # Read relationship IDs only to apply the native equipment access check.
            related = self.sudo().equipment_id.with_env(self.env)
            visible = related._filtered_access('read')
            hidden = self.sudo().filtered(lambda reading: reading.equipment_id.id not in visible.ids)
            if hidden:
                return hidden.with_env(self.env), lambda: AccessError(_('هذه القراءات خارج صلاحيات قراءة المعدات.'))
        return None

    @api.depends('meter_minutes')
    def _compute_hours_display(self):
        for reading in self:
            reading.hours_display = reading.meter_minutes / 60

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        allowed = {'equipment_id', 'measured_at', 'meter_minutes', 'source_reference'}
        prepared = []
        equipment = self.env['maintenance.equipment']
        all_assets = equipment.browse()
        defaults = self.default_get(['equipment_id'])
        for vals in vals_list:
            if vals.keys() - allowed:
                raise AccessError(_('لا يمكن تعديل بيانات المصدر الآلية.'))
            asset = equipment.browse(vals.get('equipment_id', defaults.get('equipment_id'))).exists()
            if not asset or not asset.active or not asset.mg_vessel_id or not asset.company_id:
                raise ValidationError(_('اختر معدة بحرية نشطة مرتبطة بسفينة وشركة.'))
            asset.check_access('write')
            measured = fields.Datetime.to_datetime(vals.get('measured_at'))
            minutes = vals.get('meter_minutes')
            reference = (vals.get('source_reference') or '').strip()
            if (not measured or measured > fields.Datetime.now()
                    or type(minutes) is not int or not 0 <= minutes <= 2147483647 or not reference):
                raise ValidationError(_('أدخل وقتًا غير مستقبلي وعدد دقائق صحيحًا غير سالب ومرجعًا للقراءة.'))
            ref_key = ' '.join(reference.casefold().split())
            if len(ref_key) > 250:
                raise ValidationError(_('يجب ألا يتجاوز مرجع القراءة 250 حرفًا.'))
            prepared.append((asset, measured, minutes, reference, ref_key))
            all_assets |= asset
        active_model = self.with_context({k: v for k, v in self.env.context.items() if not k.startswith('default_')})
        readings = self.browse()
        with self.env.cr.savepoint():
            if all_assets:
                all_assets._mg_pms_guard()
            for asset, measured, minutes, reference, ref_key in prepared:
                asset.invalidate_recordset(['active'])
                if not asset.active or not asset.mg_vessel_id or asset.company_id not in self.env.companies:
                    raise ValidationError(_('المعدة غير نشطة أو خارج نطاق الشركة.'))
                scope = [('equipment_id', '=', asset.id)]
                last = active_model.search(scope, limit=1)
                if last and (measured <= last.measured_at or minutes < last.meter_minutes):
                    raise ValidationError(_('لا تقبل قراءة بتاريخ قديم أو بعداد أقل من آخر قراءة.'))
                if active_model.search_count(scope + [('reference_key', '=', ref_key)], limit=1):
                    raise ValidationError(_('هذا المرجع مسجل لهذه المعدة.'))
                readings |= super(EquipmentRunningReading, active_model).create({
                    'equipment_id': asset.id, 'vessel_id': asset.mg_vessel_id.id, 'company_id': asset.company_id.id,
                    'measured_at': measured, 'meter_minutes': minutes,
                    'source_reference': reference, 'reference_key': ref_key,
                })
        all_assets.invalidate_recordset(['mg_pms_due_state', 'mg_pms_due_at_hours', 'mg_pms_latest_hours'])
        return readings

    def write(self, vals):
        if vals:
            raise AccessError(_('القراءة محفوظة ولا تُعدّل.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _mg_no_remove(self):
        raise ValidationError(_('لا تحذف قراءة تشغيل محفوظة.'))


class EquipmentRunningPlan(models.Model):
    _inherit = 'maintenance.equipment'

    mg_pms_reading_ids = fields.One2many('mg.pms.meter.reading', 'equipment_id', string='قراءات التشغيل')
    mg_pms_baseline_id = fields.Many2one('mg.pms.meter.reading', string='قراءة الأساس بعد الصيانة',
                                        check_company=True, ondelete='restrict', copy=False, tracking=True)
    mg_pms_interval_minutes = fields.Integer(string='الفترة بين الصيانات بالدقائق', copy=False, tracking=True)
    mg_pms_due_state = fields.Selection([('unconfigured', 'غير مهيأ'), ('waiting', 'لم يستحق بعد'),
                                         ('due', 'مستحق')], compute='_mg_compute_running_due')
    mg_pms_due_at_hours = fields.Float(string='يستحق عند ساعة تشغيل', compute='_mg_compute_running_due')
    mg_pms_latest_hours = fields.Float(string='آخر قراءة بالساعات', compute='_mg_compute_running_due')

    @api.depends('mg_pms_baseline_id', 'mg_pms_interval_minutes',
                 'mg_pms_reading_ids.meter_minutes', 'mg_pms_reading_ids.measured_at')
    @api.depends_context('uid', 'company')
    def _mg_compute_running_due(self):
        for asset in self:
            latest = self.env['mg.pms.meter.reading'].search([('equipment_id', '=', asset.id)], limit=1) if asset.id else self.env['mg.pms.meter.reading']
            baseline = asset.mg_pms_baseline_id
            target = (baseline.meter_minutes + asset.mg_pms_interval_minutes
                      if baseline and asset.mg_pms_interval_minutes > 0 else None)
            asset.mg_pms_latest_hours = latest.meter_minutes / 60 if latest else 0
            asset.mg_pms_due_at_hours = target / 60 if target is not None else 0
            asset.mg_pms_due_state = ('unconfigured' if target is None or not latest
                                      else 'due' if latest.meter_minutes >= target else 'waiting')

    @api.constrains('mg_pms_baseline_id', 'mg_pms_interval_minutes')
    def _mg_validate_running_plan(self):
        for asset in self:
            baseline = asset.mg_pms_baseline_id
            if (asset.mg_pms_interval_minutes < 0
                    or (baseline and baseline.equipment_id != asset)):
                raise ValidationError(_('اختر قراءة أساس للمعدة نفسها وفترة غير سالبة.'))

    @api.model_create_multi
    def create(self, vals_list):
        if any('mg_pms_reading_ids' in vals for vals in vals_list):
            raise AccessError(_('سجّل القياس من شاشة قراءات العداد بعد إنشاء المعدة.'))
        return super().create([dict(vals, mg_pms_reading_ids=[]) for vals in vals_list])

    def write(self, vals):
        if 'mg_pms_reading_ids' in vals:
            raise AccessError(_('سجّل القياس من شاشة قراءات العداد.'))
        if not {'mg_vessel_id', 'company_id'} & vals.keys():
            return super().write(vals)
        self.check_access('write')
        with self.env.cr.savepoint():
            self.lock_for_update(allow_referencing=True)
            self.invalidate_recordset(['company_id', 'mg_vessel_id'])
            moving = self.filtered(lambda r: (
                ('mg_vessel_id' in vals and (vals['mg_vessel_id'] or False) != (r.mg_vessel_id.id or False))
                or ('company_id' in vals and (vals['company_id'] or False) != (r.company_id.id or False))))
            # Check only existence to preserve historical ownership, not to expose data.
            if moving and self.env['mg.pms.meter.reading'].sudo().search_count(
                    [('equipment_id', 'in', moving.ids)], limit=1):
                raise ValidationError(_('لا يمكن نقل سجل المعدة إلى سفينة أو شركة أخرى بعد حفظ قراءة تشغيل.'))
            return super().write(vals)

    def action_mg_pms_readings(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('قراءات عداد التشغيل'),
                'res_model': 'mg.pms.meter.reading', 'view_mode': 'list,form',
                'domain': [('equipment_id', '=', self.id)], 'context': {'default_equipment_id': self.id}}
