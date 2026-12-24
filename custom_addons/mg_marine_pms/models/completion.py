from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


TEXT_FIELDS = ('mg_work', 'mg_inspection', 'mg_materials')
EVIDENCE = TEXT_FIELDS + ('mg_issue_id', 'mg_no_parts')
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

    mg_issue_id = fields.Many2one('stock.picking', string='إذن صرف المواد', copy=False,
                                  ondelete='restrict', check_company=True, tracking=True)
    mg_no_parts = fields.Boolean(string='لم تُصرف مواد', copy=False, tracking=True)
    _unique_issue = models.Constraint('UNIQUE(mg_issue_id)', 'إذن الصرف مرتبط بطلب صيانة آخر.')

    @api.constrains('mg_issue_id', 'mg_no_parts', 'equipment_id')
    def _check_issue(self):
        for row in self:
            issue = row.mg_issue_id
            if not issue:
                continue
            if row.mg_no_parts or not row.mg_ship_id:
                raise ValidationError(_('لا يمكن ربط إذن صرف دون سفينة أو عند اختيار عدم الصرف.'))
            if not self.env.user.has_group('stock.group_stock_user'):
                raise AccessError(_('يتطلب التحقق من الصرف صلاحية مستخدم المخزون.'))
            issue.check_access('read')
            root = row.mg_ship_id.stock_location_id
            lines = issue.move_line_ids
            lines.check_access('read')
            if set(lines.ids) != set(issue.sudo().move_line_ids.ids):
                raise AccessError(_("يتطلب التحقق صلاحية الاطلاع على جميع بنود الإذن."))
            if (not root or root.company_id != row.company_id or root.usage != 'internal'
                    or issue.company_id != row.company_id or issue.state != 'done' or not lines):
                raise ValidationError(_('اختر إذن صرف منجزًا من مخزون سفينة الطلب.'))
            for line in lines:
                source = line.location_id
                if (line.state != 'done' or line.company_id != row.company_id
                        or source.company_id != row.company_id or source.usage != 'internal'
                        or not source.parent_path.startswith(root.parent_path)
                        or line.location_dest_id.usage != 'production'
                        or line.location_dest_id.company_id != row.company_id
                        or line.owner_id or line.is_inventory or line.quantity <= 0
                        or not line.product_id.is_storable):
                    raise ValidationError(_('راجع بنود الصرف. يجب صرف مخزون الشركة من السفينة إلى موقع استهلاك إنتاجي تابع للشركة.'))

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
        rows._check_issue()
        if any(row.mg_ship_id and row.stage_id.done for row in rows):
            raise ValidationError(_('أنشئ طلب الصيانة البحرية في مرحلة مفتوحة.'))
        return rows

    def write(self, vals):
        keys = set(vals)
        if vals.get("mg_issue_id") and not self.env.user.has_group("stock.group_stock_user"):
            raise AccessError(_("ربط الإذن يتطلب صلاحية مستخدم المخزون."))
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
            if vals.get('mg_issue_id'):
                raise ValidationError(_('إذن الصرف البحري يتطلب سفينة.'))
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
                marine._check_issue()
                for row in marine:
                    if not row.mg_no_parts and not row.mg_issue_id:
                        raise ValidationError(_('اربط إذن الصرف أو أكّد عدم صرف مواد مع توضيح السبب.'))
                    if not row.mg_prepared_by or not all((row[key] or '').strip() for key in TEXT_FIELDS):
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
            # Check target scope before any internal maintenance-history lookup.
            if vals['mg_vessel_id']:
                self.env['mg.vessel'].browse(vals['mg_vessel_id']).check_access('write')
            self.lock_for_update()
            changed = self.filtered(lambda item: item.mg_vessel_id.id != vals['mg_vessel_id'])
            if changed and self.env['maintenance.request'].sudo().search_count([
                    ('equipment_id', 'in', changed.ids)], limit=1):
                raise ValidationError(_('لا تغيّر سفينة معدة لها سجل صيانة.'))
        return super().write(vals)
