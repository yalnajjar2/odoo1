import math

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


class Equipment(models.Model):
    _inherit = 'maintenance.equipment'

    mg_hours = fields.Float(string='ساعات التشغيل التراكمية', tracking=True, copy=False)
    mg_target_hours = fields.Float(string='موعد الصيانة بالساعات', tracking=True, copy=False)
    mg_condition_ref = fields.Char(string='مرجع بلاغ الحالة الفنية', size=128, tracking=True, copy=False)

    @api.constrains('mg_hours', 'mg_target_hours', 'mg_condition_ref', 'mg_vessel_id', 'company_id')
    def _check_meter(self):
        for item in self:
            if any(not math.isfinite(x) or x < 0 for x in (item.mg_hours, item.mg_target_hours)):
                raise ValidationError(_('أدخل ساعات تشغيل صالحة غير سالبة.'))
            if item.mg_hours or item.mg_target_hours or item.mg_condition_ref:
                if not item.mg_vessel_id or item.company_id != item.mg_vessel_id.company_id:
                    raise ValidationError(_('يجب أن تتبع المعدة شركة السفينة.'))

    def write(self, vals):
        if {'mg_hours', 'mg_vessel_id', 'company_id'} & vals.keys():
            self.check_access('write')
            self.lock_for_update()
            for item in self:
                if 'mg_hours' in vals and float(vals['mg_hours'] or 0) < item.mg_hours:
                    raise ValidationError(_('لا يمكن خفض عداد التشغيل التراكمي.'))
                if (vals.get('mg_vessel_id', item.mg_vessel_id.id) != item.mg_vessel_id.id
                        or vals.get('company_id', item.company_id.id) != item.company_id.id):
                    if self.env['maintenance.request'].sudo().search_count([
                        ('equipment_id', '=', item.id), ('mg_trigger_key', '!=', False)], limit=1):
                        raise ValidationError(_('لا يمكن نقل معدة مرتبطة بسجل صيانة حسب التشغيل أو الحالة.'))
        return super().write(vals)

    def action_mg_evaluate(self):
        self.ensure_one()
        self.check_access('write')
        self.lock_for_update()
        if not self.active or not self.mg_vessel_id or self.company_id != self.mg_vessel_id.company_id:
            raise ValidationError(_('اختر معدة بحرية نشطة ضمن شركة السفينة.'))
        self.mg_vessel_id.check_access('write')
        triggers = []
        if self.mg_target_hours and self.mg_hours >= self.mg_target_hours:
            triggers.append(('H:' + repr(self.mg_target_hours), _('صيانة عند %s ساعة', self.mg_target_hours)))
        ref = (self.mg_condition_ref or '').strip()
        if ref:
            triggers.append(('C:' + ref.casefold(), _('فحص الحالة الفنية %s', ref)))
        if not triggers:
            raise ValidationError(_('لم يبلغ العداد موعد الصيانة ولا يوجد بلاغ حالة فنية.'))
        context = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        requests = self.env['maintenance.request'].with_context(context).with_company(self.company_id)
        results = requests.browse()
        for key, subject in triggers:
            request = requests.search([('equipment_id', '=', self.id), ('mg_trigger_key', '=', key)])
            if not request:
                # Update the locked asset so stale concurrent reassignment must retry.
                super().write({'write_date': fields.Datetime.now()})
                request = requests.create({
                    'name': '%s — %s' % (self.name, subject), 'equipment_id': self.id,
                    'company_id': self.company_id.id, 'maintenance_type': 'preventive',
                    'recurring_maintenance': False, 'schedule_date': fields.Datetime.now(),
                    'stage_id': requests._default_stage().id, 'archive': False})
                if not request.stage_id or request.stage_id.done:
                    raise ValidationError(_('يجب أن تبدأ الصيانة بمرحلة مفتوحة.'))
                request._mg_stamp(key, self.mg_hours)
            results |= request
        return {'type': 'ir.actions.act_window', 'name': _('طلبات الصيانة المستحقة'),
                'res_model': 'maintenance.request', 'view_mode': 'list,form',
                'domain': [('id', 'in', results.ids)]}


class Request(models.Model):
    _inherit = 'maintenance.request'

    mg_trigger_key = fields.Char(string='معرّف الاستحقاق', readonly=True, copy=False)
    mg_trigger_hours = fields.Float(string='ساعات التشغيل عند الإنشاء', readonly=True, copy=False)
    _unique_trigger = models.Constraint('UNIQUE(equipment_id, mg_trigger_key)', 'سبق تسجيل هذا الاستحقاق للمعدة.')

    def _mg_stamp(self, key, hours):
        super().write({'mg_trigger_key': key, 'mg_trigger_hours': hours})

    @api.model_create_multi
    def create(self, vals_list):
        for vals in vals_list:
            for name in ('mg_trigger_key', 'mg_trigger_hours'):
                if name in vals or self.env.context.get('default_' + name):
                    raise AccessError(_('بيانات الاستحقاق ينشئها النظام فقط.'))
        return super().create(vals_list)

    def write(self, vals):
        if {'mg_trigger_key', 'mg_trigger_hours'} & vals.keys():
            raise AccessError(_('بيانات الاستحقاق محمية.'))
        if {'equipment_id', 'company_id', 'recurring_maintenance', 'maintenance_type'} & vals.keys():
            if self.filtered('mg_trigger_key'):
                raise ValidationError(_('لا يمكن إعادة تخصيص طلب الاستحقاق أو دمجه بالتكرار التقويمي.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _protect_trigger(self):
        if self.filtered('mg_trigger_key'):
            raise ValidationError(_('أرشف طلب الاستحقاق بدل حذفه.'))
