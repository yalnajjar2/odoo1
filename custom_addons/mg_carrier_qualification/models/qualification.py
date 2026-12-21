from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class SeaProviderQualification(models.Model):
    _name = 'mg.sea.provider.qualification'
    _inherit = ['mg.company.mixin']
    _description = 'Maritime Provider Qualification'
    _rec_name = 'reference'
    _order = 'valid_from desc, id desc'

    partner_id = fields.Many2one('res.partner', ondelete='restrict', check_company=True,
                                required=True, index=True, string='Provider')
    role = fields.Selection([
        ('booking', 'Booking provider'), ('ocean_line', 'Operating shipping line'),
        ('forwarder', 'Freight forwarder'), ('port_agent', 'Port agent'),
    ], required=True, index=True)
    origin_id = fields.Many2one('mg.location', ondelete='restrict', check_company=True,
                                required=True, string='Loading port')
    destination_id = fields.Many2one('mg.location', ondelete='restrict', check_company=True,
                                     required=True, string='Discharge port')
    valid_from = fields.Date(required=True, index=True)
    valid_until = fields.Date(required=True, index=True)
    reference = fields.Char(required=True, string='Qualification reference')
    insurance_reference = fields.Char(required=True)
    insurance_until = fields.Date(required=True)
    operational_reference = fields.Char(required=True, string='Applicable operating authorization')
    state = fields.Selection([('draft', 'Draft'), ('approved', 'Approved'), ('revoked', 'Revoked')],
                             default='draft', required=True, readonly=True, copy=False, index=True)
    approved_by_id = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict')
    approved_at = fields.Datetime(readonly=True, copy=False)
    revoked_by_id = fields.Many2one('res.users', readonly=True, copy=False, ondelete='restrict')
    revoked_at = fields.Datetime(readonly=True, copy=False)

    _controlled = {'state', 'approved_by_id', 'approved_at', 'revoked_by_id', 'revoked_at',
                   'create_uid', 'write_uid', 'create_date', 'write_date'}
    _scope_index = models.Index('(company_id, partner_id, role, origin_id, destination_id)')
    _validity = models.Constraint(
        'CHECK(valid_from <= valid_until AND valid_until <= insurance_until)',
        'Qualification dates must be covered by insurance.',
    )

    @api.constrains('origin_id', 'destination_id', 'reference', 'insurance_reference', 'operational_reference')
    def _check_evidence(self):
        for record in self:
            for port in record.origin_id | record.destination_id:
                port.check_access('read')
                if port.kind != 'port':
                    raise ValidationError(_('Qualification endpoints must be ports.'))
            if record.origin_id == record.destination_id:
                raise ValidationError(_('Loading and discharge ports must be different.'))
            if not all((value or '').strip() for value in
                       (record.reference, record.insurance_reference, record.operational_reference)):
                raise ValidationError(_('Enter the qualification, insurance and operating authorization references.'))

    @api.model_create_multi
    def create(self, vals_list):
        context_fields = {key[8:] for key in self.env.context if key.startswith('default_')}
        if self._controlled & context_fields or any(self._controlled & vals.keys() for vals in vals_list):
            raise AccessError(_('The workflow controls qualification status and approval evidence.'))
        return super().create([dict(vals, state='draft') for vals in vals_list])

    def _lock_for_change(self):
        self.check_access('write')
        self.flush_recordset()
        self.sorted('id').lock_for_update()
        self.invalidate_recordset(['state', 'write_uid'])

    def write(self, vals):
        if (self._controlled | {'company_id'}) & vals.keys():
            raise AccessError(_('The workflow controls qualification company, status and approval evidence.'))
        self._lock_for_change()
        if any(row.state != 'draft' for row in self):
            raise AccessError(_('Create a new qualification instead of editing approved or revoked evidence.'))
        return super().write(vals)

    def unlink(self):
        self.check_access('unlink')
        self._lock_for_change()
        if any(row.state != 'draft' for row in self):
            raise AccessError(_('Qualifications with approval history cannot be deleted.'))
        return super().unlink()

    def _assert_manager(self):
        self.check_access('write')
        if not self.env.user.has_group('mg_logistics_core.group_logistics_manager'):
            raise AccessError(_('A logistics manager must perform this qualification action.'))

    def action_approve(self):
        self.ensure_one()
        self._assert_manager()
        self._lock_for_change()
        if self.state != 'draft':
            raise UserError(_('Only a draft qualification can be approved.'))
        if self.create_uid == self.env.user or self.write_uid == self.env.user:
            raise AccessError(_('Approval requires a manager independent of the creator and last editor.'))
        self._check_evidence()
        if not self.partner_id.active or not self.origin_id.active or not self.destination_id.active:
            raise ValidationError(_('The provider and both ports must be active.'))
        if self.valid_until < fields.Date.today():
            raise ValidationError(_('An expired qualification cannot be approved.'))
        result = super().write({'state': 'approved', 'approved_by_id': self.env.uid,
                                'approved_at': fields.Datetime.now()})
        self._log_event('maritime_provider_qualification_approved')
        return result

    def action_revoke(self):
        self.ensure_one()
        self._assert_manager()
        self._lock_for_change()
        if self.state != 'approved':
            raise UserError(_('Only an approved qualification can be revoked.'))
        result = super().write({'state': 'revoked', 'revoked_by_id': self.env.uid,
                                'revoked_at': fields.Datetime.now()})
        self._log_event('maritime_provider_qualification_revoked')
        return result

    @api.model
    def _require_eligible(self, *, company, partner, role, origin, destination, service_date):
        """Resolve a single eligible version; never widen company or reverse direction."""
        for record in (company, partner, origin, destination):
            record.ensure_one()
            record.check_access('read')
        if company not in self.env.companies or origin.company_id != company or destination.company_id != company:
            raise AccessError(_('Qualification must match the company and both ports.'))
        if not partner.active or not origin.active or not destination.active:
            raise ValidationError(_('The provider and both ports must be active.'))
        on_date = fields.Date.to_date(service_date)
        if not on_date:
            raise ValidationError(_('A service date is required to determine eligibility.'))
        matches = self.search([
            ('company_id', '=', company.id), ('partner_id', '=', partner.id), ('role', '=', role),
            ('origin_id', '=', origin.id), ('destination_id', '=', destination.id),
            ('state', '=', 'approved'), ('valid_from', '<=', on_date), ('valid_until', '>=', on_date),
            ('insurance_until', '>=', on_date),
        ], order='id', limit=2)
        if not matches:
            raise ValidationError(_('No valid approved qualification matches this role, direction and date.'))
        if len(matches) != 1:
            raise ValidationError(_('Multiple approved qualifications match. Resolve their overlap before proceeding.'))
        return matches
