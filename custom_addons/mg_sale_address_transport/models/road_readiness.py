from math import isfinite

from odoo import _, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tools.float_utils import float_compare


class RoadTripFare(models.Model):
    _inherit = 'mg.road.trip.fare'

    def action_open_readiness_check(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('التحقق المبدئي من صلاحيات مدير النقل.'))
        if self.state != 'quoted':
            raise UserError(_('يلزم تقدير أجرة قائم قبل فحص الجاهزية.'))
        return {
            'type': 'ir.actions.act_window', 'name': _('فحص جاهزية رحلة مقترحة'),
            'res_model': 'mg.road.readiness.wizard', 'view_mode': 'form', 'target': 'new',
            'context': {'default_fare_id': self.id},
        }


class RoadReadinessWizard(models.TransientModel):
    _name = 'mg.road.readiness.wizard'
    _description = 'فحص جاهزية رحلة برية مقترحة دون حجز'
    _check_company_auto = True

    fare_id = fields.Many2one('mg.road.trip.fare', string='تقدير أجرة الرحلة', required=True,
                             readonly=True, ondelete='cascade')
    company_id = fields.Many2one(related='fare_id.company_id', readonly=True)
    vehicle_id = fields.Many2one('fleet.vehicle', string='الشاحنة', required=True, check_company=True)
    trailer_id = fields.Many2one('fleet.vehicle', string='المقطورة', check_company=True)
    driver_id = fields.Many2one('mg.transport.driver', string='السائق', required=True, check_company=True)
    category_id = fields.Many2one('mg.driver.license.category', string='فئة الرخصة المطلوبة',
                                 required=True, check_company=True)
    planned_start = fields.Datetime(string='الانطلاق المخطط', required=True)
    planned_end = fields.Datetime(string='الانتهاء المخطط', required=True)
    payload_kg = fields.Float(string='وزن الحمولة الموثق (كغ)', required=True)
    volume_m3 = fields.Float(string='حجم الحمولة الموثق (م³)', required=True)

    def action_check(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('التحقق المبدئي من صلاحيات مدير النقل.'))
        fare = self.fare_id
        fare.check_access('read')
        orders = fare.order_ids
        orders.check_access('read')
        if (fare.state != 'quoted' or not orders
                or any(order.state != 'draft' or order.mg_trip_fare_id != fare for order in orders)):
            raise UserError(_('يلزم تقدير نشط مرتبط بمسودات التجهيز قبل فحص الجاهزية.'))
        company = fare.company_id
        assets = self.vehicle_id | self.trailer_id
        assets.check_access('read')
        self.driver_id.check_access('read')
        self.category_id.check_access('read')
        if (company not in self.env.companies or not self.vehicle_id or not self.driver_id
                or not self.category_id or any(asset.company_id != company for asset in assets)
                or self.driver_id.company_id != company or self.category_id.company_id != company):
            raise ValidationError(_('يلزم شاحنة وسائق وفئة رخصة ومقطورة من الشركة نفسها عند اختيارها.'))
        if (self.vehicle_id.mg_is_trailer or self.vehicle_id == self.trailer_id
                or (self.trailer_id and not self.trailer_id.mg_is_trailer)):
            raise ValidationError(_('اختر شاحنة، ومقطورة منفصلة إن لزم.'))
        if (not self.planned_start or not self.planned_end or self.planned_start >= self.planned_end
                or self.planned_end <= fields.Datetime.now()):
            raise ValidationError(_('أدخل نافذة تشغيل صالحة لا تنتهي في الماضي.'))
        if not all(isfinite(n) and n > 0 for n in (self.payload_kg, self.volume_m3)):
            raise ValidationError(_('أدخل وزن الحمولة وحجمها الموثقين بقيم موجبة.'))
        end_date = max(self.planned_end.date(), fields.Date.context_today(self))
        for asset in assets:
            if (not asset.active or asset.mg_readiness != 'ready'
                    or not asset.mg_permit_expiry or asset.mg_permit_expiry < end_date):
                raise UserError(_('يلزم أن تكون الشاحنة والمقطورة جاهزتين بتصريح سارٍ حتى نهاية الرحلة.'))
            if (asset.mg_max_weight_kg <= 0 or asset.mg_max_volume_m3 <= 0
                    or float_compare(self.payload_kg, asset.mg_max_weight_kg, precision_digits=3) > 0
                    or float_compare(self.volume_m3, asset.mg_max_volume_m3, precision_digits=3) > 0):
                raise UserError(_('الوزن أو الحجم يتجاوز السعة المسجلة، أو أن السعة غير مهيّأة.'))
        driver = self.driver_id
        if (not driver.active or not driver.available or not driver.license_expiry or driver.license_expiry < end_date
                or self.category_id not in driver.license_category_ids):
            raise UserError(_('السائق ليس متاحًا برخصة سارية من الفئة المطلوبة.'))
        conflicting = self.env['mg.transport.trip'].search_count([
            ('company_id', '=', company.id),
            '|', '|', ('vehicle_id', 'in', assets.ids), ('trailer_id', 'in', assets.ids),
            ('driver_id', '=', driver.id),
            '|', ('state', '=', 'in_progress'), '&', '&', ('state', '=', 'assigned'),
            ('planned_start', '<', self.planned_end), ('planned_end', '>', self.planned_start),
        ])
        if conflicting:
            raise UserError(_('أحد الموارد مستخدم في رحلة قائمة أو متداخلة مع الفترة المقترحة.'))
        return {
            'type': 'ir.actions.client', 'tag': 'display_notification',
            'params': {'type': 'success', 'title': _('اجتاز الفحص المبدئي'),
                       'message': _('لم تُحجز الموارد ولم تُعتمد الرحلة. يعاد التحقق عند الإسناد.')},
        }
