from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class PortObservation(models.AbstractModel):
    _name = 'mg.port.observation.mixin'
    _description = 'Immutable Port Observation'

    @api.model
    def _mg_require_manager_input(self, vals_list, allowed):
        if not self.env.user.has_group('mg_logistics_core.group_logistics_manager'):
            raise AccessError(_('Recording port observations requires a logistics manager.'))
        if any(set(values) - allowed for values in vals_list):
            raise AccessError(_('Port observation evidence is system-controlled.'))

    @api.model
    def _mg_observation_shipments(self, parents):
        parents.sorted('id')._lock_operations()
        if any(not parent.active or parent.state == 'cancelled' for parent in parents):
            raise UserError(_('A cancelled or archived shipment cannot receive port observations.'))
        parents._touch_operation_revision()

    def write(self, vals):
        raise AccessError(_('Port observations cannot be edited.'))

    def unlink(self):
        raise AccessError(_('Port observations cannot be deleted.'))


class PortArrival(models.Model):
    _name = 'mg.port.arrival'
    _inherit = 'mg.port.observation.mixin'
    _description = 'Actual Sea Arrival'
    _rec_name = 'reference'
    _check_company_auto = True
    _order = 'arrived_at desc, id desc'

    leg_id = fields.Many2one('mg.shipment.leg', required=True, ondelete='restrict', check_company=True, index=True)
    shipment_id = fields.Many2one(related='leg_id.shipment_id', store=True, index=True)
    company_id = fields.Many2one(related='leg_id.company_id', store=True, index=True)
    port_id = fields.Many2one('mg.location', required=True, ondelete='restrict', check_company=True, readonly=True)
    arrived_at = fields.Datetime(required=True, string='Actual arrival')
    reference = fields.Char(required=True, string='Arrival evidence reference')
    tally_ids = fields.One2many('mg.port.discharge.tally', 'arrival_id', readonly=True)

    _leg_once = models.Constraint('UNIQUE(leg_id)', 'This sea leg already has an arrival record.')

    @api.model_create_multi
    def create(self, vals_list):
        self._mg_require_manager_input(vals_list, {'leg_id', 'arrived_at', 'reference'})
        prepared = []
        seen = set()
        for raw in vals_list:
            leg = self.env['mg.shipment.leg'].browse(raw.get('leg_id')).exists()
            if not leg:
                raise ValidationError(_('Select the sea leg.'))
            leg.check_access('read')
            prepared.append((raw, leg))
        self._mg_observation_shipments(self.env['mg.shipment'].browse(sorted({leg.shipment_id.id for _, leg in prepared})))
        rows = []
        for raw, leg in prepared:
            timestamp = fields.Datetime.to_datetime(raw.get('arrived_at'))
            if (leg.mode != 'sea' or leg.destination_id.kind != 'port' or not timestamp
                    or timestamp > fields.Datetime.now() or (leg.actual_start and timestamp < leg.actual_start)
                    or not (raw.get('reference') or '').strip()):
                raise ValidationError(_('Select a sea leg with destination port, actual arrival time and evidence reference.'))
            if leg.id in seen or self.search_count([('leg_id', '=', leg.id)], limit=1):
                raise ValidationError(_('This sea leg already has an arrival record.'))
            seen.add(leg.id)
            rows.append(dict(raw, port_id=leg.destination_id.id))
        safe = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(PortArrival, self.with_context(safe)).create(rows)


class PortTally(models.Model):
    _name = 'mg.port.discharge.tally'
    _inherit = 'mg.port.observation.mixin'
    _description = 'Port Discharge Tally'
    _rec_name = 'evidence_ref'
    _check_company_auto = True
    _order = 'observed_at desc, id desc'

    arrival_id = fields.Many2one('mg.port.arrival', required=True, ondelete='restrict', check_company=True, index=True)
    shipment_id = fields.Many2one(related='arrival_id.shipment_id', store=True, index=True)
    company_id = fields.Many2one(related='arrival_id.company_id', store=True, index=True)
    cargo_id = fields.Many2one('mg.shipment.line', required=True, ondelete='restrict', check_company=True, index=True)
    bill_id = fields.Many2one('mg.shipment.document', required=True, ondelete='restrict', check_company=True,
                              string='Bill of lading version')
    unit_id = fields.Many2one('uom.uom', required=True, ondelete='restrict', readonly=True, string='Cargo base unit')
    declared_qty = fields.Float(required=True, digits='Product Unit of Measure', string='Declared on bill')
    discharged_qty = fields.Float(required=True, digits='Product Unit of Measure', string='Cumulative discharged')
    stage = fields.Selection([('partial', 'Partial tally'), ('final', 'Final tally')], required=True, default='partial')
    shortage = fields.Float(readonly=True, digits='Product Unit of Measure', string='Final shortage')
    excess = fields.Float(readonly=True, digits='Product Unit of Measure', string='Final excess')
    observed_at = fields.Datetime(required=True)
    evidence_ref = fields.Char(required=True, string='Tally evidence reference')
    reason = fields.Text(string='Correction reason')
    revision = fields.Integer(required=True, readonly=True, copy=False)
    previous_id = fields.Many2one('mg.port.discharge.tally', ondelete='restrict', readonly=True, check_company=True)

    _once = models.Constraint('UNIQUE(arrival_id, cargo_id, revision)', 'Tally revisions must be unique per cargo line.')

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {'arrival_id', 'cargo_id', 'bill_id', 'declared_qty', 'discharged_qty', 'stage',
                   'observed_at', 'evidence_ref', 'reason'}
        self._mg_require_manager_input(vals_list, allowed)
        prepared = []
        for raw in vals_list:
            a = self.env['mg.port.arrival'].browse(raw.get('arrival_id')).exists()
            c = self.env['mg.shipment.line'].browse(raw.get('cargo_id')).exists()
            b = self.env['mg.shipment.document'].browse(raw.get('bill_id')).exists()
            if not a or not c or not b:
                raise ValidationError(_('Select the arrival, cargo line and bill of lading.'))
            for record in (a, c, b):
                record.check_access('read')
            prepared.append((raw, a, c, b))
        self._mg_observation_shipments(self.env['mg.shipment'].browse(sorted({a.shipment_id.id for _, a, _, _ in prepared})))
        rows, seen = [], set()
        for raw, arrival, cargo, bill in prepared:
            key = (arrival.id, cargo.id)
            if cargo.shipment_id != arrival.shipment_id or bill.shipment_id != arrival.shipment_id or bill.document_type not in ('bl', 'hbl', 'mbl', 'waybill'):
                raise ValidationError(_('The cargo line and eligible transport document must belong to the arrival shipment.'))
            when = fields.Datetime.to_datetime(raw.get('observed_at'))
            if not when or not arrival.arrived_at <= when <= fields.Datetime.now() or not (raw.get('evidence_ref') or '').strip():
                raise ValidationError(_('Enter a tally reference and a time between arrival and now.'))
            declared, discharged = raw.get('declared_qty'), raw.get('discharged_qty')
            if any(type(x) not in (int, float) or not isfinite(x) or x < 0 for x in (declared, discharged)) or declared <= 0:
                raise ValidationError(_('Use finite quantities: bill greater than zero and discharge zero or greater.'))
            if key in seen:
                raise ValidationError(_('Record one revision per cargo and arrival at a time.'))
            seen.add(key)
            prev = self.search([('arrival_id', '=', arrival.id), ('cargo_id', '=', cargo.id)], order='revision desc', limit=1)
            stage = raw.get('stage', 'partial')
            if prev and not (raw.get('reason') or '').strip():
                raise ValidationError(_('A later tally revision requires an explanation.'))
            if prev and (when < prev.observed_at or (prev.stage == 'final' and stage != 'final')):
                raise ValidationError(_('A revision cannot precede the previous tally or reopen a final tally.'))
            rows.append(dict(raw, unit_id=cargo.uom_id.id, stage=stage, previous_id=prev.id,
                             revision=prev.revision + 1 if prev else 1,
                             shortage=max(0.0, declared-discharged) if stage == 'final' else 0.0,
                             excess=max(0.0, discharged-declared) if stage == 'final' else 0.0))
        safe = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(PortTally, self.with_context(safe)).create(rows)


class ShipmentLeg(models.Model):
    _inherit = 'mg.shipment.leg'

    def write(self, vals):
        if {'mode', 'destination_id', 'actual_start'} & vals.keys():
            self.check_access('write')
            self.shipment_id._lock_operations()
            if self.env['mg.port.arrival'].sudo().search_count([('leg_id', 'in', self.ids)], limit=1):
                raise UserError(_('Sea destination, mode and departure are locked after arrival is recorded.'))
        return super().write(vals)


class ShipmentLine(models.Model):
    _inherit = 'mg.shipment.line'

    def write(self, vals):
        if {'product_id', 'uom_id', 'shipment_id'} & vals.keys():
            self.check_access('write')
            self.shipment_id._lock_operations()
            if self.env['mg.port.discharge.tally'].sudo().search_count([('cargo_id', 'in', self.ids)], limit=1):
                raise UserError(_('Cargo identity and unit are locked after discharge tally.'))
        return super().write(vals)


class Shipment(models.Model):
    _inherit = 'mg.shipment'

    mg_port_arrival_ids = fields.One2many('mg.port.arrival', 'shipment_id', readonly=True, string='Actual sea arrivals')
