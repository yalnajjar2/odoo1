import os

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError

from .maps import RoutingError, route_by_addresses


_MAP_FIELDS = {
    'mg_map_state', 'mg_map_distance_km', 'mg_map_duration_minutes',
    'mg_map_geometry', 'mg_map_calculated_at', 'mg_map_provider', 'mg_map_queue_eligible',
}


class Company(models.Model):
    _inherit = 'res.company'

    mg_road_map_enabled = fields.Boolean(
        string='حساب مسافة النقل بالعناوين تلقائيًا', groups='base.group_system',
        help='يرسل عنوانَي الشارع دون أسماء الأطراف إلى مزود الخرائط المحدد عند تشغيل المهمة، وليس في الطلبات التاريخية.',
    )


class DeliverySite(models.Model):
    _inherit = 'res.partner'

    mg_road_map_export_ok = fields.Boolean(
        string='عنوان منشأة تجارية معتمد لإرساله إلى مزود الخرائط',
        groups='base.group_system', copy=False,
        help='لا تفعّل هذا الخيار لعناوين السكن أو العناوين التي تمثل بيانات شخصية.',
    )


    def write(self, vals):
        address_fields = {'street', 'street2', 'zip', 'city', 'state_id', 'country_id'}
        result = super().write(vals)
        if address_fields & vals.keys() and 'mg_road_map_export_ok' not in vals:
            # The original write has already checked this user's rights. Only
            # withdraw existing consent on the same records, never grant it.
            granted = self.sudo().filtered('mg_road_map_export_ok')
            if granted:
                super(DeliverySite, granted).write({'mg_road_map_export_ok': False})
        return result


class TransportOrder(models.Model):
    _inherit = 'mg.transport.order'

    mg_map_queue_eligible = fields.Boolean(readonly=True, copy=False, index=True)
    mg_map_state = fields.Selection([
        ('pending', 'بانتظار الخرائط'), ('ready', 'مسافة قيادة مقاسة'),
        ('changed', 'العنوان تغيّر'), ('ambiguous', 'عنوان غير محدد بدقة'),
        ('restricted', 'العنوان غير مخوّل للمشاركة مع الخرائط'),
        ('no_road', 'لا يوجد مسار ملاحي مؤكد'), ('provider', 'مزود الخرائط غير متاح'),
    ], default='pending', required=True, readonly=True, copy=False, index=True)
    mg_map_distance_km = fields.Float(string='مسافة القيادة حسب الخرائط (كم)', digits=(16, 3), readonly=True, copy=False)
    mg_map_duration_minutes = fields.Float(string='مدة القيادة التقديرية (دقائق)', digits=(16, 1), readonly=True, copy=False)
    mg_map_geometry = fields.Json(readonly=True, copy=False, groups='mg_land_transport.group_transport_manager')
    mg_map_calculated_at = fields.Datetime(string='تاريخ قياس الخرائط', readonly=True, copy=False)
    mg_map_provider = fields.Char(string='مصدر قياس المسافة', readonly=True, copy=False)

    @api.model_create_multi
    def create(self, vals_list):
        if any(_MAP_FIELDS & vals.keys() for vals in vals_list):
            raise AccessError(_('بيانات مسافة الخرائط تُسجل من نتيجة المزود فقط.'))
        safe_context = {k: v for k, v in self.env.context.items() if k not in {'default_' + f for f in _MAP_FIELDS}}
        safe_self = self.with_context(safe_context)
        default_company = safe_self.default_get(['company_id']).get('company_id') or self.env.company.id
        for vals in vals_list:
            company_id = vals.get('company_id') or default_company
            company = self.env.companies.filtered(lambda c: c.id == company_id)
            if not company:
                raise AccessError(_('شركة أمر النقل غير متاحة للمستخدم.'))
            config = company.sudo()
            if config.mg_address_transport_enabled and config.mg_road_map_enabled:
                raise UserError(_('أنشئ أمر النقل الجديد من إذن تجهيز مكتمل. لا تُستخدم المسارات المعرّفة مسبقًا.'))
        return super(TransportOrder, safe_self).create(vals_list)

    def write(self, vals):
        if _MAP_FIELDS & vals.keys():
            raise AccessError(_('لا يمكن إدخال مسافة الخرائط أو هندسة المسار يدويًا.'))
        return super().write(vals)

    @api.model
    def _from_validated_loading(self, sale, picking):
        prior_exists = bool(self.search_count([('mg_loading_picking_id', '=', picking.id)], limit=1))
        order = super()._from_validated_loading(sale, picking)
        if (not prior_exists and order.mg_predeparture_source
                and order.company_id.sudo().mg_road_map_enabled):
            super(TransportOrder, order).write({'mg_map_queue_eligible': True})
        return order

    def action_retry_map_estimate(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('إعادة طلب قياس الخرائط من صلاحيات مدير النقل.'))
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset(['mg_map_state', 'state', 'mg_map_queue_eligible'])
        if (self.state == 'draft' and self.mg_map_queue_eligible
                and self.mg_map_state in ('provider', 'ambiguous', 'no_road', 'restricted')):
            super(TransportOrder, self).write({'mg_map_state': 'pending'})
        return True

    def _mg_map_address_pair(self):
        self.ensure_one()
        if not self.mg_predeparture_source or self.route_id or not self.mg_loading_picking_id:
            raise RoutingError('changed')
        origin = self.mg_loading_warehouse_id.partner_id
        destination = self.mg_ship_to_id
        current = (
            origin.with_context(lang=self.create_uid.lang).contact_address,
            destination.with_context(lang=self.create_uid.lang).contact_address,
        )
        if current != (self.mg_loading_address, self.mg_ship_to_address):
            raise RoutingError('changed')
        if not all(partner.sudo().mg_road_map_export_ok for partner in (origin, destination)):
            raise RoutingError('restricted')
        result = []
        for partner in (origin, destination):
            if not partner.country_id.code or not (partner.street or partner.street2):
                raise RoutingError('ambiguous')
            result.append((partner._display_address(without_company=True).strip(), partner.country_id.code))
        return result

    def _mg_run_map_calculation(self, key):
        self.ensure_one()
        if self.state != 'draft' or self.mg_map_state != 'pending' or not self.mg_map_queue_eligible:
            return
        if not self.try_lock_for_update(allow_referencing=True):
            return
        self.invalidate_recordset(['state', 'mg_map_state', 'mg_map_queue_eligible', 'route_id'])
        if self.state != 'draft' or self.mg_map_state != 'pending' or not self.mg_map_queue_eligible:
            return
        try:
            distance, duration, geometry = route_by_addresses(*self._mg_map_address_pair(), key)
        except RoutingError as issue:
            super(TransportOrder, self).write({'mg_map_state': str(issue)})
        else:
            super(TransportOrder, self).write({
                'mg_map_state': 'ready', 'mg_map_distance_km': distance / 1000,
                'mg_map_duration_minutes': duration / 60, 'mg_map_provider': 'openrouteservice / OpenStreetMap',
                'mg_map_geometry': geometry, 'mg_map_calculated_at': fields.Datetime.now(),
            })

    @api.model
    def _cron_mg_calculate_map_routes(self):
        key = os.environ.get('MG_ORS_API_KEY')
        if not key:
            return
        # Dedicated service execution reads only business records from companies
        # whose administrators deliberately enabled this integration.
        records = self.sudo().search([
            ('company_id.mg_road_map_enabled', '=', True), ('state', '=', 'draft'),
            ('mg_predeparture_source', '=', True), ('route_id', '=', False),
            ('mg_map_state', '=', 'pending'), ('mg_map_queue_eligible', '=', True),
        ], order='id', limit=1)
        for order in records:
            order.with_company(order.company_id)._mg_run_map_calculation(key)
