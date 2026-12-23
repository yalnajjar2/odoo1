from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


EVIDENCE = ('mg_work', 'mg_inspection', 'mg_materials')
STAMP = ('mg_prepared_by', 'mg_approved_by', 'mg_approved_at')


class Completion(models.Model):
    _inherit = 'maintenance.request'

    mg_ship_id = fields.Many2one(related='equipment_id.mg_vessel_id', compute_sudo=False)
    mg_work = fields.Text(string='الأعمال المنجزة', copy=False, tracking=True)
    mg_inspection = fields.Text(string='نتيجة الفحص ومرجعه', copy=False, tracking=True)
    mg_materials = fields.Text(string='مراجع صرف المواد أو سبب عدم الصرف', copy=False, tracking=True)
    mg_prepared_by = fields.Many2one('res.users', string='معدّ الأدلة', readonly=True, copy=False)
    mg_approved_by = fields.Many2one('res.users', string='معتمد الإنجاز', readonly=True, copy=False, tracking=True)
    mg_approved_at = fields.Datetime(string='وقت الاعتماد', readonly=True, copy=False, tracking=True)

    @api.model_create_multi
    def create(self, vals_list):
        if any(self.env.context.get('default_' + key) for key in STAMP + EVIDENCE):
            raise AccessError(_('لا تقبل أدلة الإنجاز أو الاعتمادات كقيم افتراضية.'))
        for vals in vals_list:
            if set(STAMP).intersection(vals):
                raise AccessError(_('هوية معدّ الأدلة والمعتمد يحددها النظام.'))
            if any(vals.get(key) for key in EVIDENCE):
                vals['mg_prepared_by'] = self.env.uid
        rows = super().create(vals_list)
        if any(row.mg_ship_id and row.stage_id.done for row in rows):
            raise ValidationError(_('أنشئ طلب الصيانة البحرية في مرحلة مفتوحة.'))
        return rows

    def write(self, vals):
        keys = set(vals)
        if keys.intersection(STAMP):
            raise AccessError(_('لا يمكن تعديل سجل اعتماد الإنجاز مباشرة.'))
        if not keys.intersection(EVIDENCE + ('stage_id', 'equipment_id', 'company_id', 'close_date')):
            return super().write(vals)
        self.check_access('write')
        self.lock_for_update()
        marine = self.filtered('mg_ship_id')
        if 'equipment_id' in vals:
            target = self.env['maintenance.equipment'].browse(vals['equipment_id'])
            target.check_access('read')
            if any(r.equipment_id != target and (r.mg_ship_id or target.mg_vessel_id) for r in self):
                raise ValidationError(_('لا يمكن نقل طلب من معدة بحرية أو إليها بعد إنشائه.'))
        if not marine:
            return super().write(vals)
        if len(marine) != len(self):
            raise ValidationError(_('حدّث طلبات الصيانة البحرية في دفعة مستقلة.'))
        if 'company_id' in vals and any(r.company_id.id != vals['company_id'] for r in marine):
            raise ValidationError(_('لا يمكن تغيير شركة طلب الصيانة البحرية.'))
        if vals.get('close_date') and any(not r.stage_id.done for r in marine):
            raise ValidationError(_('يتحدد تاريخ الإغلاق عند اعتماد الإنجاز.'))
        if keys.intersection(EVIDENCE):
            if 'stage_id' in keys or any(r.stage_id.done for r in marine):
                raise ValidationError(_('احفظ الأدلة في طلب مفتوح قبل تغيير المرحلة.'))
            if not set(EVIDENCE).issubset(keys) and any(
                    r.mg_prepared_by and r.mg_prepared_by != self.env.user for r in marine):
                raise ValidationError(_('عند تغيير معدّ الأدلة أعد تقديم جميع بيانات الإنجاز.'))
            vals = dict(vals, mg_prepared_by=self.env.uid)
        if 'stage_id' in keys:
            if len(set(marine.mapped("done"))) > 1:
                raise ValidationError(_("افصل الطلبات المنجزة عن المفتوحة عند تغيير المرحلة."))
            done = self.env['maintenance.stage'].browse(vals['stage_id']).done
            if done or any(r.stage_id.done for r in marine):
                if not self.env.user.has_group('maintenance.group_equipment_manager'):
                    raise AccessError(_('اعتماد الإنجاز وإعادة الفتح يتطلبان مدير صيانة.'))
                marine.mapped('mg_ship_id').check_access('write')
            if done:
                for row in marine:
                    if not row.mg_prepared_by or not all((row[key] or '').strip() for key in EVIDENCE):
                        raise ValidationError(_('وثّق الإنجاز والفحص والمواد قبل الإغلاق.'))
                    if self.env.user in (row.mg_prepared_by, row.create_uid):
                        raise AccessError(_('يجب أن يعتمد الإغلاق مدير مستقل عن المنشئ ومعدّ الأدلة.'))
                if not all(r.stage_id.done for r in marine):
                    vals = dict(vals, mg_approved_by=self.env.uid, mg_approved_at=fields.Datetime.now())
            elif any(r.stage_id.done for r in marine):
                vals = dict(vals, mg_approved_by=False, mg_approved_at=False,
                            mg_prepared_by=False, **dict.fromkeys(EVIDENCE, False))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_marine_completion(self):
        if any(r.mg_ship_id and (r.mg_prepared_by or r.stage_id.done) for r in self):
            raise ValidationError(_('أرشف طلب الصيانة الموثق بدل حذفه.'))


class Stage(models.Model):
    _inherit = 'maintenance.stage'

    def write(self, vals):
        if 'done' in vals:
            self.check_access('write')
            changed = self.filtered(lambda stage: stage.done != bool(vals['done']))
            if changed and self.env['maintenance.request'].sudo().search_count([
                    ('stage_id', 'in', changed.ids),
                    ('equipment_id.mg_vessel_id', '!=', False)], limit=1):
                raise ValidationError(_('أنشئ مرحلة جديدة بدل تغيير معنى مرحلة مستخدمة في طلبات بحرية.'))
        return super().write(vals)


class Equipment(models.Model):
    _inherit = 'maintenance.equipment'

    def write(self, vals):
        if 'mg_vessel_id' in vals:
            self.check_access('write')
            self.lock_for_update()
            changed = self.filtered(lambda item: item.mg_vessel_id.id != vals['mg_vessel_id'])
            if changed and self.env['maintenance.request'].sudo().search_count([
                    ('equipment_id', 'in', changed.ids)], limit=1):
                raise ValidationError(_('لا تغيّر سفينة معدة لها سجل صيانة.'))
        return super().write(vals)
