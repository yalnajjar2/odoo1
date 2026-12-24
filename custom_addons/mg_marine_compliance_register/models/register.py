from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class FrozenComplianceRecord(models.AbstractModel):
    _name = 'mg.marine.compliance.frozen'
    _description = 'Retained compliance draft record'

    def _prepared(self, rows, allowed):
        if not self.env.user.has_group('mg_marine_compliance_register.group_drafter'):
            raise AccessError(_('Only a designated compliance drafter may file this record.'))
        if any(key.startswith('default_') and key[8:] not in allowed for key in self.env.context):
            raise AccessError(_('Do not supply internal register fields.'))
        if any(vals.keys() - allowed for vals in rows):
            raise AccessError(_('Do not supply internal register fields.'))
        defaults = self.default_get(sorted(allowed))
        return [{**defaults, **vals} for vals in rows]

    def _clean_text(self, vals, keys):
        for key in keys:
            value = vals.get(key)
            if not isinstance(value, str) or not value.strip():
                raise ValidationError(_('Complete the reference and supporting information.'))
            vals[key] = value.strip()

    def write(self, vals):
        if vals:
            raise AccessError(_('Filed compliance drafts are retained and cannot be edited.'))
        return super().write(vals)

    def copy(self, default=None):
        raise AccessError(_('Filed compliance drafts cannot be duplicated.'))

    @api.ondelete(at_uninstall=False)
    def _keep_history(self):
        raise AccessError(_('Filed compliance drafts cannot be deleted.'))


class ComplianceReference(models.Model):
    _name = 'mg.marine.compliance.reference'
    _description = 'Maritime Compliance Reference'
    _inherit = 'mg.marine.compliance.frozen'
    _order = 'code, edition, id'

    name = fields.Char(string='Reference title', required=True)
    company_id = fields.Many2one('res.company', required=True, index=True,
                                default=lambda self: self.env.company, ondelete='restrict')
    code = fields.Char(string='Reference code', required=True, index=True)
    edition = fields.Char(string='Edition identifier', required=True)
    source_reference = fields.Char(string='Source citation supplied by the team', required=True)
    scope_notes = fields.Text(string='Draft scope notes', required=True)
    _edition_unique = models.Constraint(
        'UNIQUE(company_id, code, edition)', 'This reference edition already exists for the company.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        names = {'name', 'company_id', 'code', 'edition', 'source_reference', 'scope_notes'}
        entries = self._prepared(vals_list, names)
        for vals in entries:
            if vals.get('company_id') not in self.env.companies.ids:
                raise AccessError(_('Select an enabled company.'))
            self._clean_text(vals, names - {'company_id'})
        return super().create(entries)


class ApplicabilityDraft(models.Model):
    _name = 'mg.marine.compliance.proposal'
    _description = 'Vessel Applicability Proposal'
    _inherit = 'mg.marine.compliance.frozen'
    _rec_name = 'proposal_ref'
    _order = 'id desc'
    _check_company_auto = True

    reference_id = fields.Many2one('mg.marine.compliance.reference', string='Reference edition', required=True,
                                    index=True, ondelete='restrict')
    company_id = fields.Many2one(related='reference_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one('mg.vessel', required=True, index=True, ondelete='restrict', check_company=True)
    proposal_ref = fields.Char(string='Proposal reference', required=True)
    tentative = fields.Selection([
        ('possible', 'May apply'), ('unlikely', 'May not apply'), ('undetermined', 'Needs assessment'),
    ], string='Tentative applicability', required=True)
    rationale = fields.Text(string='Basis for proposal', required=True)
    state = fields.Selection([
        ('draft', 'Draft proposal'), ('reviewed', 'Reviewed internally'),
    ], string='Review status', required=True, default='draft', readonly=True)
    reviewed_by_id = fields.Many2one('res.users', string='Reviewed by', readonly=True, copy=False, ondelete='restrict')
    reviewed_at = fields.Datetime(string='Reviewed at', readonly=True, copy=False)
    _proposal_unique = models.Constraint(
        'UNIQUE(reference_id, vessel_id, proposal_ref)', 'This proposal reference already exists for the vessel and edition.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        entries = self._prepared(vals_list, {'reference_id', 'vessel_id', 'proposal_ref', 'tentative', 'rationale'})
        for vals in entries:
            self._clean_text(vals, {'proposal_ref', 'rationale'})
            reference = self.env['mg.marine.compliance.reference'].browse(vals.get('reference_id'))
            vessel = self.env['mg.vessel'].browse(vals.get('vessel_id'))
            if not reference or not vessel:
                raise ValidationError(_('Select a reference edition and a vessel.'))
            reference.check_access('read')
            vessel.check_access('read')
            if reference.company_id != vessel.company_id:
                raise ValidationError(_('The vessel and reference edition must belong to the same company.'))
        return super().create(entries)

    def action_record_internal_review(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_marine_compliance_register.group_reviewer'):
            raise AccessError(_('Only a designated compliance reviewer may record a review.'))
        self.reference_id.check_access('read')
        self.vessel_id.check_access('read')
        if self.reference_id.company_id != self.vessel_id.company_id:
            raise ValidationError(_('The vessel and reference edition must belong to the same company.'))
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        if self.env.user == self.create_uid:
            raise AccessError(_('The proposal author cannot record the independent review.'))
        if self.state != 'reviewed':
            super(FrozenComplianceRecord, self).write({
                'state': 'reviewed', 'reviewed_by_id': self.env.uid, 'reviewed_at': fields.Datetime.now(),
            })
        return True
