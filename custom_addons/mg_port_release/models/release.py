from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class PortRelease(models.Model):
    _name = 'mg.port.documentary.release'
    _description = 'Port Documentary Release Evidence'
    _rec_name = 'external_reference'
    _check_company_auto = True
    _order = 'id desc'

    leg_id = fields.Many2one('mg.shipment.leg', required=True, ondelete='restrict', check_company=True, index=True)
    shipment_id = fields.Many2one(related='leg_id.shipment_id', store=True, index=True)
    company_id = fields.Many2one(related='leg_id.company_id', store=True, index=True)
    port_id = fields.Many2one('mg.location', required=True, readonly=True, ondelete='restrict', check_company=True)
    authority = fields.Char(string='External issuing authority')
    external_reference = fields.Char(required=True, string='External release reference')
    issued_at = fields.Datetime()
    valid_until = fields.Datetime()
    customs_id = fields.Many2one('mg.shipment.document', string='Release authorization document', ondelete='restrict', check_company=True)
    delivery_id = fields.Many2one('mg.shipment.document', string='Delivery order version', ondelete='restrict', check_company=True)
    transport_id = fields.Many2one('mg.shipment.document', string='Bill of lading version', ondelete='restrict', check_company=True)
    state = fields.Selection([('draft', 'Pending review'), ('verified', 'Internally verified'),
                              ('withdrawn', 'Withdrawn')], required=True, default='draft', readonly=True, copy=False)
    prepared_by_id = fields.Many2one('res.users', readonly=True, ondelete='restrict', copy=False)
    last_editor_id = fields.Many2one('res.users', readonly=True, ondelete='restrict', copy=False)
    review_by_id = fields.Many2one('res.users', readonly=True, ondelete='restrict', copy=False)
    review_at = fields.Datetime(readonly=True, copy=False)
    withdrawn_by_id = fields.Many2one('res.users', readonly=True, ondelete='restrict', copy=False)
    withdrawn_at = fields.Datetime(readonly=True, copy=False)
    withdrawal_reason = fields.Text(readonly=True, copy=False)
    active_leg_id = fields.Many2one('mg.shipment.leg', readonly=True, ondelete='restrict', check_company=True, copy=False)
    effective = fields.Boolean(compute='_compute_effective', string='Effective documentary verification')

    _live_once = models.Constraint('UNIQUE(active_leg_id)', 'Only one verified release may be active for a sea leg.')
    _input = {'authority', 'external_reference', 'issued_at', 'valid_until', 'customs_id', 'delivery_id', 'transport_id'}

    @api.depends('state', 'issued_at', 'valid_until', 'shipment_id.active', 'shipment_id.state')
    def _compute_effective(self):
        now = fields.Datetime.now()
        for record in self:
            record.effective = bool(record.state == 'verified' and record.issued_at and record.valid_until
                                    and record.issued_at <= now < record.valid_until
                                    and record.shipment_id.active and record.shipment_id.state != 'cancelled')

    def _check_scope(self, require_all=False):
        for row in self:
            shipment = row.shipment_id
            if row.leg_id.mode != 'sea' or row.leg_id.destination_id != row.port_id or row.port_id.kind != 'port':
                raise ValidationError(_('Select a sea leg whose destination is the recorded port.'))
            attachments = set()
            for source, kinds in (
                (row.customs_id, ('customs',)), (row.delivery_id, ('delivery',)),
                (row.transport_id, ('bl', 'hbl', 'mbl', 'waybill')),
            ):
                if not source:
                    if require_all:
                        raise ValidationError(_('Complete all three shipment document checks before verification.'))
                    continue
                source.check_access('read')
                if source.shipment_id != shipment or source.document_type not in kinds:
                    raise ValidationError(_('Each document must match the required type and this shipment.'))
                attachment = source.attachment_id
                attachment.check_access('read')
                if attachment.type != 'binary' or not attachment.file_size or attachment.public:
                    raise ValidationError(_('Verification evidence must be a nonempty private document.'))
                if attachment.id in attachments:
                    raise ValidationError(_('Each required check must use a separate document file.'))
                attachments.add(attachment.id)

    def _check_manager(self):
        self.check_access('write')
        if not self.env.user.has_group('mg_logistics_core.group_logistics_manager'):
            raise AccessError(_('Documentary verification requires a logistics manager.'))

    @api.model_create_multi
    def create(self, vals_list):
        sources = []
        for vals in vals_list:
            if set(vals) - (self._input | {'leg_id'}):
                raise AccessError(_('Documentary release status and audit fields are system-controlled.'))
            leg = self.env['mg.shipment.leg'].browse(vals.get('leg_id')).exists()
            if not leg:
                raise ValidationError(_('Select a sea leg.'))
            leg.check_access('read')
            if not (vals.get('external_reference') or '').strip():
                raise ValidationError(_('Enter the external release reference.'))
            sources.append((vals, leg))
        parents = self.env['mg.shipment'].browse(sorted({leg.shipment_id.id for _, leg in sources}))
        parents._lock_operations()
        if any(not s.active or s.state == 'cancelled' for s in parents):
            raise UserError(_('Cancelled or archived shipments cannot receive release evidence.'))
        safe = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        records = super(PortRelease, self.with_context(safe)).create([
            dict(vals, port_id=leg.destination_id.id, state='draft', prepared_by_id=self.env.uid, last_editor_id=self.env.uid) for vals, leg in sources
        ])
        records._check_scope()
        parents._touch_operation_revision()
        return records

    def write(self, vals):
        self.check_access('write')
        if set(vals) - self._input:
            raise AccessError(_('Documentary release status and audit fields are system-controlled.'))
        parents = self.shipment_id.sorted('id')
        parents._lock_operations()
        self.invalidate_recordset(['state'])
        if any(row.state != 'draft' for row in self):
            raise AccessError(_('Reviewed documentary evidence cannot be edited.'))
        result = super().write(dict(vals, last_editor_id=self.env.uid))
        self._check_scope()
        parents._touch_operation_revision()
        return result

    def unlink(self):
        raise AccessError(_('Documentary release history cannot be deleted.'))

    def action_verify(self):
        self.ensure_one()
        self._check_manager()
        parent = self.shipment_id
        parent._lock_operations()
        self.invalidate_recordset(['state', 'prepared_by_id', 'last_editor_id'])
        if self.state != 'draft' or not parent.active or parent.state == 'cancelled':
            raise UserError(_('Verify only pending evidence for an active shipment.'))
        if self.prepared_by_id == self.env.user or self.last_editor_id == self.env.user:
            raise AccessError(_('Verification requires an independent reviewer.'))
        self._check_scope(require_all=True)
        now = fields.Datetime.now()
        if not (self.authority or '').strip() or not (self.external_reference or '').strip() or not self.issued_at or not self.valid_until or not self.issued_at <= now < self.valid_until:
            raise ValidationError(_('Enter the issuing authority, reference and a currently valid period.'))
        if self.search_count([('active_leg_id', '=', self.leg_id.id)], limit=1):
            raise ValidationError(_('Withdraw the previous verification before recording a replacement.'))
        result = super().write({'state': 'verified', 'review_by_id': self.env.uid, 'review_at': now,
                                'active_leg_id': self.leg_id.id})
        parent._touch_operation_revision()
        self._log_release_event('port_documentary_release_verified')
        return result

    def _log_release_event(self, key):
        self.shipment_id._log_event(key, str(self.id))

    def action_open_withdrawal(self):
        self.ensure_one()
        self._check_manager()
        return {'type': 'ir.actions.act_window', 'name': _('Withdraw documentary verification'),
                'res_model': 'mg.port.release.withdraw', 'view_mode': 'form', 'target': 'new',
                'context': {'default_release_id': self.id}}

    def _withdraw(self, reason):
        self.ensure_one()
        self._check_manager()
        parent = self.shipment_id
        parent._lock_operations()
        self.invalidate_recordset(['state'])
        if self.state != 'verified' or not (reason or '').strip():
            raise ValidationError(_('Withdrawal requires verified evidence and a reason.'))
        result = super().write({'state': 'withdrawn', 'withdrawn_by_id': self.env.uid,
                                'withdrawn_at': fields.Datetime.now(), 'withdrawal_reason': reason,
                                'active_leg_id': False})
        parent._touch_operation_revision()
        self._log_release_event('port_documentary_release_withdrawn')
        return result


class ReleaseWithdrawal(models.TransientModel):
    _name = 'mg.port.release.withdraw'
    _description = 'Withdraw Port Documentary Verification'

    release_id = fields.Many2one('mg.port.documentary.release', required=True, ondelete='cascade')
    reason = fields.Text(required=True)

    def action_withdraw(self):
        self.ensure_one()
        self.release_id._withdraw(self.reason)
        return {'type': 'ir.actions.act_window_close'}


class Shipment(models.Model):
    _inherit = 'mg.shipment'

    mg_documentary_release_ids = fields.One2many('mg.port.documentary.release', 'shipment_id',
                                                string='Port documentary release', readonly=True)


class ShipmentLeg(models.Model):
    _inherit = 'mg.shipment.leg'

    def write(self, vals):
        if {'mode', 'destination_id'} & vals.keys():
            self.check_access('write')
            self.shipment_id._lock_operations()
            if self.env['mg.port.documentary.release'].sudo().search_count(
                [('leg_id', 'in', self.ids), ('state', 'in', ('verified', 'withdrawn'))], limit=1
            ):
                raise UserError(_('The sea leg destination and mode are locked after release review.'))
        return super().write(vals)
