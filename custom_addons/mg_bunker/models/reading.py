import math
from uuid import UUID, uuid4
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError, UserError


BUSINESS_FIELDS = frozenset({'tank_id', 'client_reference', 'observed_at', 'quantity',
                             'correction_of_id', 'correction_reason', 'remarks', 'voyage_id'})
PROTECTED_FIELDS = frozenset({'company_id', 'vessel_id', 'received_at', 'reported_by_id',
                              'capacity_at_capture', 'uom_id', 'create_uid', 'create_date'})


class BunkerReading(models.Model):
    _name = 'mg.bunker.reading'
    _description = 'Recorded Field Fuel Reading'
    _rec_name = 'client_reference'
    _order = 'observed_at desc, id desc'
    _check_company_auto = True

    tank_id = fields.Many2one('mg.bunker.tank', string='Tank', required=True, ondelete='restrict', check_company=True)
    voyage_id = fields.Many2one('mg.voyage', string='Related Voyage', ondelete='restrict', check_company=True)
    vessel_id = fields.Many2one(related='tank_id.vessel_id', store=True, index=True)
    company_id = fields.Many2one(related='tank_id.company_id', store=True, index=True)
    client_reference = fields.Char(string='Unique Submission Reference', required=True, copy=False, index=True, default=lambda self: str(uuid4()))
    observed_at = fields.Datetime(string='Actual Observation Time', required=True)
    quantity = fields.Float(string='Measured Quantity', required=True)
    received_at = fields.Datetime(string='System Receipt Time', required=True, readonly=True)
    reported_by_id = fields.Many2one('res.users', string='Recorded By', required=True, readonly=True, ondelete='restrict')
    capacity_at_capture = fields.Float(string='Capacity at Receipt', readonly=True, required=True)
    uom_id = fields.Many2one('uom.uom', string='Recorded Unit of Measure', required=True, readonly=True, ondelete='restrict')
    correction_of_id = fields.Many2one('mg.bunker.reading', string='Corrects Reading', ondelete='restrict', check_company=True)
    correction_reason = fields.Text(string='Correction Reason')
    remarks = fields.Text(string='Observation Notes')
    _receipt_unique = models.Constraint('UNIQUE(company_id, client_reference)', 'This submission reference is already recorded for the company.')
    _correction_unique = models.Constraint('UNIQUE(correction_of_id)', 'This reading has already been corrected. Correct the latest reading in the chain.')

    @api.model
    def _normalize_capture(self, values):
        if set(values) - BUSINESS_FIELDS or any('default_' + f in self.env.context for f in PROTECTED_FIELDS):
            raise UserError(_('Do not enter source data, receipt timestamps, or the recorder identity directly.'))
        values = dict(values)
        if not {'tank_id', 'client_reference', 'observed_at', 'quantity'} <= values.keys():
            raise ValidationError(_('Explicitly enter the tank, submission reference, observation time, and quantity, including zero readings.'))
        for key in ('correction_of_id', 'correction_reason', 'remarks', 'voyage_id'):
            values.setdefault(key, self.env.context.get('default_' + key, False))
        for key in ('correction_reason', 'remarks'):
            values[key] = values[key] or False
        if isinstance(values['quantity'], bool):
            raise ValidationError(_('Enter an explicit numeric quantity.'))
        tank = self.env['mg.bunker.tank'].browse(values['tank_id']).exists()
        tank.check_access('read')
        if not tank:
            raise ValidationError(_('The tank does not exist.'))
        voyage = self.env['mg.voyage'].browse(values['voyage_id']).exists()
        if values['voyage_id'] and not voyage:
            raise ValidationError(_('The voyage does not exist.'))
        if voyage:
            voyage.check_access('read')
            if voyage.vessel_id != tank.vessel_id:
                raise ValidationError(_('The voyage and tank must refer to the same vessel.'))
        try:
            values['client_reference'] = str(UUID(values['client_reference']))
            values['observed_at'] = fields.Datetime.to_datetime(values['observed_at'])
            quantity = float(values['quantity'])
        except (ValueError, TypeError, AttributeError):
            raise ValidationError(_('The submission reference, observation time, or quantity is invalid.')) from None
        if not values['observed_at'] or not math.isfinite(quantity) or quantity < 0:
            raise ValidationError(_('Observation time is required and quantity must be finite and non-negative.'))
        values['quantity'] = quantity
        correction = self.browse(values.get('correction_of_id')).exists()
        if values.get('correction_of_id') and not correction:
            raise ValidationError(_('The original reading does not exist.'))
        if correction:
            correction.check_access('read')
            if correction.tank_id != tank or not (values.get('correction_reason') or '').strip():
                raise ValidationError(_('A correction requires a reading for the same tank and a documented reason.'))
        return values, tank

    @api.model_create_multi
    def create(self, vals_list):
        normalized = []
        for vals in vals_list:
            values, tank = self._normalize_capture(vals)
            if not tank.active:
                raise UserError(_('You cannot record a new reading for an archived tank.'))
            if values['voyage_id']:
                self.env['mg.voyage'].browse(values['voyage_id'])._mg_bunker_capture_touch()
            values.update(received_at=fields.Datetime.now(), reported_by_id=self.env.uid,
                          capacity_at_capture=tank.capacity, uom_id=tank.uom_id.id)
            normalized.append(values)
        return super().create(normalized)

    @api.model
    def capture(self, values):
        """JSON-2 friendly retry entry point; unique SQL key arbitrates races.

        A serialization/unique collision requires a fresh transaction retry.
        Never return another sender's hidden record or overwrite a prior payload.
        """
        self.check_access('create')
        values, tank = self._normalize_capture(values)
        prior = self.search([('company_id', '=', tank.company_id.id),
                             ('client_reference', '=', values['client_reference'])], limit=1)
        if prior:
            for key in BUSINESS_FIELDS:
                actual = prior[key]
                if key in ('tank_id', 'correction_of_id', 'voyage_id'):
                    actual = actual.id or False
                expected = values.get(key, False)
                if actual != expected:
                    raise UserError(_('The resubmission contains different data. Use a new reference and a documented correction.'))
            return prior.id
        return self.create(values).id

    def write(self, vals):
        raise UserError(_('This reading is preserved. Create a linked correction instead of modifying the original.'))

    def unlink(self):
        raise UserError(_('Recorded readings cannot be deleted.'))
