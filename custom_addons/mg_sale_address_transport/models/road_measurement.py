from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class RoadTripMeasurement(models.Model):
    _name = 'mg.road.trip.measurement'
    _description = 'دليل قياس حمولة رحلة برية'
    _check_company_auto = True

    authorization_id = fields.Many2one('mg.road.trip.authorization', required=True,
                                        ondelete='restrict', check_company=True)
    company_id = fields.Many2one('res.company', required=True, readonly=True)
    source_kind = fields.Selection([('weighbridge', 'ميزان'), ('warehouse', 'محضر مستودع'),
                                    ('other', 'مرجع موثّق آخر')], required=True)
    source_reference = fields.Char(required=True)
    measured_at = fields.Datetime(required=True)
    weight_kg = fields.Float(required=True)
    volume_m3 = fields.Float(required=True)
    manifest = fields.Json(readonly=True, copy=False)
    approval_request_id = fields.Many2one('mg.approval.request', readonly=True, required=True,
                                          ondelete='restrict', check_company=True, copy=False)
    _unique_evidence = models.Constraint(
        'UNIQUE(authorization_id, source_kind, source_reference)',
        'سبق تسجيل مرجع القياس لهذا الاعتماد.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        self.check_access('create')
        if not self.env.user.has_group('mg_sale_address_transport.group_road_measurement_recorder'):
            raise AccessError(_('يلزم تفويض تسجيل القياسات.'))
        allowed = {'authorization_id', 'source_kind', 'source_reference', 'measured_at', 'weight_kg', 'volume_m3'}
        values = []
        for vals in vals_list:
            if set(vals) - allowed:
                raise AccessError(_('لا يمكن تغيير مصدر الربط أو الشركة أو أثر الاعتماد يدويًا.'))
            auth = self.env['mg.road.trip.authorization'].browse(vals.get('authorization_id')).exists()
            if not auth:
                raise ValidationError(_('اختر طلب اعتماد الأجرة المرجعي.'))
            auth.check_access('read')
            auth.fare_id._lock_sources()
            auth.lock_for_update(allow_referencing=True)
            auth.invalidate_recordset()
            if auth.company_id not in self.env.companies or not auth._approval_is_valid():
                raise UserError(_('يلزم اعتماد أجرة صالح وقائمة أذون ما زالت مطابقة.'))
            manifest = auth.fare_id._mg_source_manifest()
            if manifest != auth.source_manifest:
                raise UserError(_('تغيّرت قائمة التحميل المعتمدة.'))
            reference = (vals.get('source_reference') or '').strip()
            measured_at = fields.Datetime.to_datetime(vals.get('measured_at'))
            if (not reference or not measured_at or measured_at > fields.Datetime.now()
                    or not all(isfinite(vals.get(key, 0)) and vals.get(key, 0) > 0
                               for key in ('weight_kg', 'volume_m3'))):
                raise ValidationError(_('سجّل مرجعًا وتاريخ قياس غير مستقبلي ووزنًا وحجمًا موجبين.'))
            values.append(dict(vals, source_reference=reference, company_id=auth.company_id.id,
                               approval_request_id=auth.approval_request_id.id, manifest=manifest))
        model = self.with_context({k: v for k, v in self.env.context.items() if not k.startswith('default_')})
        return super(RoadTripMeasurement, model).create(values)

    def write(self, vals):
        if vals:
            raise AccessError(_('دليل القياس محفوظ ولا يُعدّل.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _mg_keep_evidence(self):
        raise UserError(_('دليل القياس محفوظ ولا يُحذف.'))


class RoadTripAuthorization(models.Model):
    _inherit = 'mg.road.trip.authorization'

    def action_open_measurements(self):
        self.ensure_one()
        self.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': _('أدلة قياس الحمولة'),
                'res_model': 'mg.road.trip.measurement', 'view_mode': 'list,form',
                'domain': [('authorization_id', '=', self.id)],
                'context': {'default_authorization_id': self.id}}
