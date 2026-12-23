from contextvars import ContextVar

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


# Process-local scope only. RPC contexts cannot opt in to a native scheduled copy.
_closing = ContextVar('mg_closing_requests', default=None)


class MarineRequest(models.Model):
    _inherit = 'maintenance.request'

    mg_previous_id = fields.Many2one('maintenance.request', string='طلب الصيانة السابق',
                                     readonly=True, copy=False, check_company=True, ondelete='restrict')
    mg_next_ids = fields.One2many('maintenance.request', 'mg_previous_id',
                                 string='الصيانة التالية', readonly=True, copy=False)
    _one_successor = models.Constraint('UNIQUE(mg_previous_id)', 'تم إنشاء الطلب التالي لهذه الدورة.')

    @api.model_create_multi
    def create(self, vals_list):
        if self.env.context.get('default_mg_previous_id') or self.env.context.get('default_mg_next_ids') or any(
                vals.get('mg_previous_id') or vals.get('mg_next_ids') for vals in vals_list):
            raise AccessError(_('لا يمكن إدخال رابط دورة الصيانة يدويًا.'))
        return super().create(vals_list)

    def write(self, vals):
        if {'mg_previous_id', 'mg_next_ids'} & vals.keys():
            raise AccessError(_('يتولى النظام ربط دورات الصيانة.'))
        if {'equipment_id', 'company_id'} & vals.keys():
            self.check_access('write')
            self.lock_for_update()
            for request in self:
                if (request.mg_previous_id or request.mg_next_ids) and (
                    vals.get('equipment_id', request.equipment_id.id) != request.equipment_id.id
                    or vals.get('company_id', request.company_id.id) != request.company_id.id
                ):
                    raise ValidationError(_('لا يمكن تغيير المعدة أو الشركة في سلسلة صيانة مرتبطة.'))
        if not vals.get('stage_id') or not self.env['maintenance.stage'].browse(vals['stage_id']).done:
            return super().write(vals)
        self.check_access('write')
        marine = self.filtered(lambda r: r.recurring_maintenance and r.maintenance_type == 'preventive'
                               and r.equipment_id.mg_vessel_id)
        if not marine:
            return super().write(vals)
        marine.lock_for_update()
        for request in marine:
            if not request.schedule_date or not request.repeat_unit or not request.repeat_type or (
                    request.repeat_type == "until" and not request.repeat_until):
                raise ValidationError(_("حدّد موعد الصيانة ودورية التكرار وتاريخ النهاية عند انطباقه."))
        if {'equipment_id', 'company_id', 'maintenance_type', 'recurring_maintenance',
            'repeat_interval', 'repeat_type', 'repeat_unit', 'repeat_until', 'schedule_date'} & vals.keys():
            raise ValidationError(_('احفظ تعديلات الجدولة قبل إغلاق الصيانة في عملية مستقلة.'))
        token = _closing.set(marine)
        try:
            return super().write(vals)
        finally:
            _closing.reset(token)

    def copy(self, default=None):
        closing = _closing.get()
        if not closing or self not in closing or self.env.cr != closing.env.cr:
            return super().copy(default)
        self.ensure_one()
        if self.mg_next_ids:
            return self.mg_next_ids
        successor = super().copy(default)
        super(MarineRequest, successor).write({'mg_previous_id': self.id})
        return successor

    @api.ondelete(at_uninstall=False)
    def _prevent_removing_marine_cycle(self):
        if self.mapped('mg_previous_id') or self.mapped('mg_next_ids'):
            raise ValidationError(_('أرشف طلب الصيانة المرتبط بدل حذفه.'))
