from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import UserError, ValidationError


class TripOperationMixin(models.AbstractModel):
    _name = 'mg.trip.operation.mixin'
    _description = 'مرجع عمليات الرحلة'
    _check_company_auto = True
    _order = 'observed_at desc, id desc'
    _rec_name = 'reference'

    trip_id = fields.Many2one('mg.transport.trip', string='الرحلة', required=True,
                              ondelete='restrict', check_company=True, index=True)
    company_id = fields.Many2one(related='trip_id.company_id', store=True, index=True)
    vehicle_id = fields.Many2one(related='trip_id.vehicle_id', string='القاطرة', store=True, index=True)
    driver_id = fields.Many2one(related='trip_id.driver_id', string='سائق الرحلة', store=True)
    observed_at = fields.Datetime(string='وقت الواقعة', required=True, default=fields.Datetime.now, index=True)
    reference = fields.Char(string='المرجع', required=True, copy=False)
    notes = fields.Text(string='ملاحظات')

    @api.model
    def _allowed_trip_states(self):
        return ('assigned', 'in_progress')

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get(['trip_id', 'observed_at', 'reference'])
        prepared = []
        protected = {'vehicle_id', 'driver_id', 'company_id'}
        if any(f'default_{key}' in self.env.context for key in protected):
            raise ValidationError(_('تُحدد القاطرة والسائق والشركة من الرحلة نفسها.'))
        for original in vals_list:
            vals = dict(defaults, **original)
            if protected & original.keys():
                raise ValidationError(_('تُحدد القاطرة والسائق والشركة من الرحلة نفسها.'))
            ref = (vals.get('reference') or '').strip().upper()
            if not ref:
                raise ValidationError(_('أدخل مرجعًا لتجنب تكرار تسجيل الواقعة.'))
            vals['reference'] = ref
            prepared.append(vals)
        trip_ids = sorted({vals['trip_id'] for vals in prepared if vals.get('trip_id')})
        trips = self.env['mg.transport.trip'].browse(trip_ids).exists()
        if len(trips) != len(trip_ids):
            raise ValidationError(_('الرحلة المحددة غير موجودة.'))
        trips.check_access('read')
        trips.lock_for_update()
        if any(trip.state not in self._allowed_trip_states() for trip in trips):
            raise UserError(_('حالة الرحلة لا تسمح بتسجيل هذه الواقعة.'))
        return super().create(prepared)

    @api.constrains('observed_at', 'trip_id')
    def _check_observed_at(self):
        for record in self:
            when = record.observed_at
            if when and when > fields.Datetime.now():
                raise ValidationError(_('لا يمكن تسجيل واقعة بتاريخ مستقبلي.'))
            trip = record.trip_id
            if when and trip.actual_end and when > trip.actual_end:
                raise ValidationError(_('وقت الواقعة لا يمكن أن يلي انتهاء الرحلة.'))

    def write(self, vals):
        raise UserError(_('السجل التشغيلي محفوظ للتتبع ولا يُعدل.'))

    @api.ondelete(at_uninstall=False)
    def _prevent_unlink(self):
        raise UserError(_('السجل التشغيلي محفوظ للتتبع ولا يُحذف.'))


class TripCheckpoint(models.Model):
    _name = 'mg.trip.checkpoint'
    _inherit = 'mg.trip.operation.mixin'
    _description = 'نقطة تتبع يدوية'
    _reference_unique = models.Constraint('UNIQUE(trip_id, reference)', 'مرجع التتبع مستخدم في هذه الرحلة.')

    location_id = fields.Many2one('mg.location', string='الموقع المرجعي', ondelete='restrict', check_company=True)
    location_label = fields.Char(string='وصف الموقع')
    event_type = fields.Selection([
        ('check', 'تحديث موقع'), ('arrival', 'وصول'), ('departure', 'مغادرة'), ('delay', 'تأخير'),
    ], string='نوع التحديث', required=True, default='check')

    @api.constrains('location_id', 'location_label')
    def _check_location(self):
        for event in self:
            if not event.location_id and not (event.location_label or '').strip():
                raise ValidationError(_('حدّد موقعًا مرجعيًا أو أدخل وصف الموقع.'))


class TripFuelLog(models.Model):
    _name = 'mg.trip.fuel.log'
    _inherit = 'mg.trip.operation.mixin'
    _description = 'تعبئة وقود القاطرة'
    _reference_unique = models.Constraint('UNIQUE(trip_id, reference)', 'مرجع التعبئة مستخدم في هذه الرحلة.')

    station_name = fields.Char(string='محطة التعبئة', required=True)
    volume_liters = fields.Float(string='الكمية باللتر', required=True)
    odometer_km = fields.Float(string='قراءة العداد بالكيلومتر', required=True)

    @api.constrains('volume_liters', 'odometer_km', 'station_name')
    def _check_quantities(self):
        for log in self:
            if not (log.station_name or '').strip():
                raise ValidationError(_('أدخل اسم محطة التعبئة.'))
            if not isfinite(log.volume_liters) or log.volume_liters <= 0:
                raise ValidationError(_('كمية الوقود يجب أن تكون رقمًا موجبًا.'))
            if not isfinite(log.odometer_km) or log.odometer_km < 0:
                raise ValidationError(_('قراءة العداد لا يمكن أن تكون سالبة.'))


class TripExpenseEvidence(models.Model):
    _name = 'mg.trip.expense.evidence'
    _inherit = 'mg.trip.operation.mixin'
    _description = 'مستند مصروف أو سلفة تشغيلية'
    _reference_unique = models.Constraint('UNIQUE(trip_id, reference)', 'مرجع المصروف مستخدم في هذه الرحلة.')

    expense_type = fields.Selection([
        ('fuel', 'تكلفة الوقود'), ('toll', 'رسوم الطرق'), ('maintenance', 'صيانة طارئة'),
        ('allowance', 'بدل السائق'), ('advance', 'سلفة السائق'), ('other', 'مصروف آخر'),
    ], string='نوع المستند', required=True)
    amount = fields.Monetary(string='المبلغ', required=True)
    currency_id = fields.Many2one('res.currency', string='العملة', required=True,
                                  default=lambda self: self.env.company.currency_id)
    evidence_note = fields.Char(string='بيان المستند', required=True)

    @api.model
    def _allowed_trip_states(self):
        return ('assigned', 'in_progress', 'delivered')

    @api.constrains('amount', 'currency_id', 'evidence_note')
    def _check_amount(self):
        for item in self:
            if not isfinite(item.amount) or item.currency_id.compare_amounts(item.amount, 0) <= 0:
                raise ValidationError(_('أدخل مبلغًا موجبًا وفق دقة العملة.'))
            if not (item.evidence_note or '').strip():
                raise ValidationError(_('أدخل بيان المستند.'))


class TransportTrip(models.Model):
    _inherit = 'mg.transport.trip'

    checkpoint_ids = fields.One2many('mg.trip.checkpoint', 'trip_id', string='سجل التتبع',
                                     groups='mg_land_transport.group_transport_user', copy=False)
    fuel_log_ids = fields.One2many('mg.trip.fuel.log', 'trip_id', string='سجل الوقود',
                                   groups='mg_land_transport.group_transport_user', copy=False)
    expense_evidence_ids = fields.One2many('mg.trip.expense.evidence', 'trip_id', string='المصاريف والسلف',
                                           groups='mg_land_transport.group_transport_manager', copy=False)
    last_checkpoint_id = fields.Many2one('mg.trip.checkpoint', string='آخر موقع مُبلغ عنه',
                                         compute='_compute_last_checkpoint', compute_sudo=False,
                                         groups='mg_land_transport.group_transport_user')
    last_checkpoint_location = fields.Char(string='الموقع المبلّغ عنه', compute='_compute_last_checkpoint',
                                          compute_sudo=False, groups='mg_land_transport.group_transport_user')
    last_checkpoint_at = fields.Datetime(string='وقت آخر تحديث', compute='_compute_last_checkpoint',
                                        compute_sudo=False, groups='mg_land_transport.group_transport_user')

    @api.depends('checkpoint_ids.observed_at', 'checkpoint_ids.location_id.name', 'checkpoint_ids.location_label')
    def _compute_last_checkpoint(self):
        for trip in self:
            trip.last_checkpoint_id = trip.checkpoint_ids.sorted(
                key=lambda row: (row.observed_at, row.id), reverse=True)[:1]
            last = trip.last_checkpoint_id
            trip.last_checkpoint_location = (last.location_id.display_name or last.location_label) if last else False
            trip.last_checkpoint_at = last.observed_at if last else False
