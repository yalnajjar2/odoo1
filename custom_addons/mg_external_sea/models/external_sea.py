from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class Shipment(models.Model):
    _inherit = 'mg.shipment'

    mg_external_sea_ids = fields.One2many(
        'mg.external.sea.revision', 'shipment_id', copy=False, string='External Sea Freight')


class ShipmentLeg(models.Model):
    _inherit = 'mg.shipment.leg'

    mg_external_sea_ids = fields.One2many('mg.external.sea.revision', 'leg_id', copy=False)

    def write(self, vals):
        material = {'mode', 'origin_id', 'destination_id', 'sequence'}
        if material.intersection(vals):
            self.mapped('shipment_id')._lock_operations()
            if self.env['mg.external.sea.revision'].search_count([('leg_id', 'in', self.ids)], limit=1):
                raise UserError(_('A recorded sea leg cannot be rerouted; use a separate leg.'))
        return super().write(vals)


class ExternalSeaRevision(models.Model):
    _name = 'mg.external.sea.revision'
    _description = 'External Sea Freight Revision'
    _rec_name = 'booking_ref'
    _order = 'leg_id, revision desc'
    _check_company_auto = True

    shipment_id = fields.Many2one('mg.shipment', required=True, index=True, ondelete='restrict', check_company=True)
    company_id = fields.Many2one('res.company', related='shipment_id.company_id', store=True, index=True)
    leg_id = fields.Many2one('mg.shipment.leg', required=True, index=True, ondelete='restrict', check_company=True)
    revision = fields.Integer(required=True, readonly=True, copy=False)
    previous_id = fields.Many2one('mg.external.sea.revision', readonly=True, ondelete='restrict', check_company=True)
    status = fields.Selection([('draft', 'Draft'), ('filed', 'Filed')], default='draft', required=True,
                              readonly=True, copy=False)
    event_kind = fields.Selection([('booking', 'Booking confirmed'), ('shipped', 'Shipped')],
                                  default='booking', required=True)
    booking_ref = fields.Char(required=True)
    booking_provider_id = fields.Many2one('res.partner', string='Booking provider', ondelete='restrict',
                                         check_company=True, required=True)
    shipping_line_id = fields.Many2one('res.partner', string='Operating shipping line', ondelete='restrict',
                                       check_company=True)
    forwarding_agent_id = fields.Many2one('res.partner', ondelete='restrict', check_company=True)
    port_agent_id = fields.Many2one('res.partner', ondelete='restrict', check_company=True)
    vessel_name = fields.Char(string='External vessel name')
    voyage_ref = fields.Char(string='External voyage reference')
    imo_ref = fields.Char(string='IMO reference (as supplied)')
    waybill_id = fields.Many2one('mg.shipment.document', string='Transport document revision', ondelete='restrict',
                                 check_company=True)
    departed_at = fields.Datetime(string='Actual departure')
    reason = fields.Text(string='Revision reason')
    filed_at = fields.Datetime(readonly=True, copy=False)
    filed_by_id = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict')
    booking_provider_label = fields.Char(readonly=True, copy=False)
    shipping_line_label = fields.Char(readonly=True, copy=False)
    forwarding_agent_label = fields.Char(readonly=True, copy=False)
    port_agent_label = fields.Char(readonly=True, copy=False)

    _revision_uniq = models.Constraint('UNIQUE(leg_id, revision)', 'Sea leg revisions must be unique.')
    _controlled = {'revision', 'previous_id', 'status', 'filed_at', 'filed_by_id', 'company_id',
                   'booking_provider_label', 'shipping_line_label', 'forwarding_agent_label',
                   'port_agent_label', 'create_uid', 'write_uid', 'create_date', 'write_date'}

    def _guard_parent(self):
        parents = self.mapped('shipment_id').sorted('id')
        parents._lock_operations()
        if any(shipment.state == 'cancelled' or not shipment.active for shipment in parents):
            raise UserError(_('A cancelled or archived shipment cannot receive new sea evidence.'))
        return parents

    @api.constrains('shipment_id', 'leg_id', 'waybill_id')
    def _check_scope(self):
        for row in self:
            row.leg_id.check_access('read')
            if row.leg_id.shipment_id != row.shipment_id or row.leg_id.mode != 'sea':
                raise ValidationError(_('Select a sea leg from this shipment.'))
            if row.waybill_id:
                row.waybill_id.check_access('read')
                if row.waybill_id.shipment_id != row.shipment_id or row.waybill_id.document_type not in (
                        'bl', 'hbl', 'mbl', 'waybill'):
                    raise ValidationError(_('Select a bill of lading or sea waybill from this shipment.'))

    @api.model_create_multi
    def create(self, vals_list):
        defaults = self.default_get(['shipment_id', 'leg_id'])
        if any(self._controlled.intersection(vals) for vals in vals_list):
            raise AccessError(_('Sea evidence status and revision are system-controlled.'))
        if self._controlled.intersection(key[8:] for key in self.env.context if key.startswith('default_')):
            raise AccessError(_('Sea evidence status and revision cannot be supplied through defaults.'))
        prepared = [{**defaults, **vals} for vals in vals_list]
        parents = self.env['mg.shipment'].browse(sorted({v.get('shipment_id') for v in prepared if v.get('shipment_id')}))
        parents._lock_operations()
        seen = set()
        for values in prepared:
            shipment = self.env['mg.shipment'].browse(values.get('shipment_id'))
            leg = self.env['mg.shipment.leg'].browse(values.get('leg_id'))
            if not shipment or not leg or shipment.state == 'cancelled' or not shipment.active:
                raise ValidationError(_('Select an active shipment and one of its sea legs.'))
            leg.check_access('read')
            if leg.shipment_id != shipment or leg.mode != 'sea':
                raise ValidationError(_('Select a sea leg from this shipment.'))
            previous = self.search([('leg_id', '=', leg.id)], order='revision desc', limit=1)
            if leg.id in seen or (previous and previous.status != 'filed'):
                raise UserError(_('File the existing draft before creating the next sea revision.'))
            seen.add(leg.id)
            values.update(revision=previous.revision + 1 if previous else 1, previous_id=previous.id, status='draft')
        records = super().create(prepared)
        records._check_scope()
        parents._touch_operation_revision()
        return records

    def write(self, vals):
        self.check_access('write')
        if (self._controlled | {'shipment_id', 'leg_id'}).intersection(vals):
            raise AccessError(_('Sea evidence scope and revision are system-controlled.'))
        parents = self._guard_parent()
        self.invalidate_recordset(['status'])
        if any(row.status != 'draft' for row in self):
            raise AccessError(_('Filed evidence is immutable; record a new revision.'))
        result = super().write(vals)
        parents._touch_operation_revision()
        return result

    def unlink(self):
        self.check_access('unlink')
        parents = self._guard_parent()
        self.invalidate_recordset(['status'])
        if any(row.status == 'filed' for row in self):
            raise AccessError(_('Filed evidence cannot be deleted.'))
        result = super().unlink()
        parents._touch_operation_revision()
        return result

    def action_file(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_logistics_core.group_logistics_manager'):
            raise AccessError(_('A logistics manager must file sea evidence.'))
        parents = self._guard_parent()
        self.invalidate_recordset(['status'])
        if self.status == 'filed':
            return True
        if self.create_uid == self.env.user or self.write_uid == self.env.user:
            raise AccessError(_('An independent manager must file sea evidence.'))
        self._check_scope()
        if not (self.booking_ref or '').strip():
            raise ValidationError(_('A booking reference is required.'))
        if self.previous_id and not (self.reason or '').strip():
            raise ValidationError(_('Explain why the sea evidence was revised.'))
        if self.previous_id.event_kind == 'shipped' and self.event_kind != 'shipped':
            raise ValidationError(_('Shipped evidence cannot return to booking.'))
        if self.event_kind == 'shipped' and (
            not (self.vessel_name or '').strip() or not (self.voyage_ref or '').strip()
            or not self.shipping_line_id or not self.departed_at or self.departed_at > fields.Datetime.now()
        ):
            raise ValidationError(_('Shipped evidence requires a vessel, voyage, operating line and actual departure.'))
        if self.event_kind == 'booking' and self.departed_at:
            raise ValidationError(_('Record actual departure on a shipped revision.'))
        result = super().write({
            'status': 'filed', 'filed_by_id': self.env.uid, 'filed_at': fields.Datetime.now(),
            'booking_provider_label': self.booking_provider_id.name,
            'shipping_line_label': self.shipping_line_id.name,
            'forwarding_agent_label': self.forwarding_agent_id.name,
            'port_agent_label': self.port_agent_id.name,
        })
        parents._touch_operation_revision()
        return result
