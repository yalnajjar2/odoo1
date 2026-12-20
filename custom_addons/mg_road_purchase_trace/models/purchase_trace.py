from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class RoadPurchaseTrace(models.Model):
    _name = 'mg.road.purchase.trace'
    _description = 'مرجع شراء خدمة مرتبطة برحلة برية معتمدة'
    _rec_name = 'purchase_line_id'
    _check_company_auto = True

    company_id = fields.Many2one(related='authorization_id.company_id', store=True, index=True)
    authorization_id = fields.Many2one(
        'mg.road.trip.authorization', string='اعتماد أجرة الرحلة', required=True,
        check_company=True, ondelete='restrict', copy=False, index=True)
    purchase_line_id = fields.Many2one(
        'purchase.order.line', string='بند خدمة النقل في المشتريات', required=True,
        check_company=True, ondelete='restrict', copy=False, index=True)
    purchase_order_id = fields.Many2one(related='purchase_line_id.order_id', string='أمر الشراء')
    authorization_state = fields.Selection(related='authorization_id.state', string='حالة اعتماد النقل')
    purchase_state = fields.Selection(related='purchase_line_id.state', string='حالة أمر الشراء')
    carrier_id = fields.Many2one(related='purchase_line_id.partner_id', string='المورد / الناقل')

    _one_trip_per_line = models.Constraint(
        'UNIQUE(purchase_line_id)', 'بند شراء خدمة النقل مرتبط مسبقًا برحلة؛ استخدم بندًا مستقلًا لكل رحلة.')

    @api.model
    def _mg_purchase_trace_roles(self):
        return (self.env.user.has_group('mg_land_transport.group_transport_manager')
                and self.env.user.has_group('purchase.group_purchase_manager'))

    @api.model
    def _mg_check_purchase_trace_roles(self):
        if not self._mg_purchase_trace_roles():
            raise AccessError(_('توثيق ربط النقل بالمشتريات يتطلب صلاحيتَي إدارة النقل والمشتريات.'))

    @api.model
    def _search(self, domain, *args, **kwargs):
        if not self.env.su and not self._mg_purchase_trace_roles():
            return super()._search([('id', '=', False)], *args, **kwargs)
        return super()._search(domain, *args, **kwargs)

    def _check_access(self, operation):
        if self and not self._mg_purchase_trace_roles():
            return self, lambda: AccessError(_('لا تملك صلاحية الوصول إلى مراجع مشتريات النقل.'))
        return super()._check_access(operation)

    @api.model_create_multi
    def create(self, vals_list):
        self._mg_check_purchase_trace_roles()
        prepared = []
        for vals in vals_list:
            if set(vals) - {'authorization_id', 'purchase_line_id'}:
                raise AccessError(_('لا تدخل سوى مرجع اعتماد الرحلة وبند الشراء.'))
            auth_id, line_id = vals.get('authorization_id'), vals.get('purchase_line_id')
            if any(type(record_id) is not int or record_id <= 0 for record_id in (auth_id, line_id)):
                raise ValidationError(_('اعتماد الرحلة وبند الشراء مطلوبان.'))
            auth = self.env['mg.road.trip.authorization'].browse(auth_id)
            line = self.env['purchase.order.line'].browse(line_id)
            if not auth.exists() or not line.exists():
                raise ValidationError(_('اعتماد الرحلة وبند الشراء مطلوبان.'))
            auth.check_access('read')
            line.check_access('read')
            line.order_id.check_access('read')
            if auth.company_id != line.company_id or auth.company_id not in self.env.companies:
                raise ValidationError(_('يجب أن يكون الاعتماد وبند الشراء في نفس الشركة المسموح بها.'))
            # Keep the trace's source states consistent while the link is first recorded.
            auth.lock_for_update(allow_referencing=True)
            line.order_id.lock_for_update(allow_referencing=True)
            line.lock_for_update(allow_referencing=True)
            auth.invalidate_recordset()
            line.order_id.invalidate_recordset()
            line.invalidate_recordset()
            if (line.order_id.state != 'purchase' or line.display_type or line.is_downpayment
                    or line.product_id.type != 'service' or not isfinite(line.product_qty) or line.product_qty <= 0):
                raise ValidationError(_('اختر بند خدمة بكمية موجبة من أمر شراء مؤكد.'))
            auth._require_approved()
            prepared.append({'authorization_id': auth.id, 'purchase_line_id': line.id})
        clean_context = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(RoadPurchaseTrace, self.with_context(clean_context)).create(prepared)

    def write(self, vals):
        if vals:
            raise AccessError(_('مرجع شراء النقل ثابت بعد التوثيق.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _mg_no_trace_deletion(self):
        raise UserError(_('لا يمكن حذف مرجع شراء موثق. ألغِ أمر الشراء وفق مساره القياسي عند الحاجة.'))


class RoadAuthorization(models.Model):
    _inherit = 'mg.road.trip.authorization'

    def action_open_purchase_trace(self):
        self.ensure_one()
        self.check_access('read')
        self.env['mg.road.purchase.trace']._mg_check_purchase_trace_roles()
        return {
            'type': 'ir.actions.act_window', 'name': _('مشتريات الناقل المرتبطة'),
            'res_model': 'mg.road.purchase.trace', 'view_mode': 'list,form',
            'domain': [('authorization_id', '=', self.id)], 'target': 'current',
            'context': {'default_authorization_id': self.id, 'default_company_id': self.company_id.id},
        }
