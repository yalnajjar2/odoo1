from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class InsuranceEdition(models.Model):
    _name = 'mg.marine.insurance.edition'
    _description = 'Maritime Insurance Document Edition'
    _rec_name = 'document_ref'
    _order = 'id desc'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, index=True,
                                default=lambda self: self.env.company, ondelete='restrict')
    vessel_id = fields.Many2one('mg.vessel', required=True, index=True, ondelete='restrict', check_company=True)
    issuer_id = fields.Many2one('res.partner', string='Issuer contact', required=True,
                                ondelete='restrict', check_company=True)
    issuer_label = fields.Char(string='Issuer name at filing', required=True, readonly=True)
    document_ref = fields.Char(string='Insurance document reference', required=True, index=True)
    edition = fields.Char(string='Document edition', required=True)
    source_reference = fields.Char(string='Internal archive reference', required=True)
    issued_on = fields.Date(string='Document issue date')
    stated_start = fields.Date(string='Start date stated on document')
    stated_end = fields.Date(string='End date stated on document')
    scope_note = fields.Text(string='Document scope note')
    state = fields.Selection([
        ('filed', 'Filed reference'), ('reviewed', 'Reference reviewed'),
    ], string='Reference review status', default='filed', required=True, readonly=True)
    reviewed_by_id = fields.Many2one('res.users', string='Reference reviewed by', readonly=True, ondelete='restrict')
    reviewed_at = fields.Datetime(string='Reference reviewed at', readonly=True)
    _edition_unique = models.Constraint(
        'UNIQUE(company_id, vessel_id, issuer_id, document_ref, edition)',
        'This insurance document edition already exists for the company, vessel and issuer.',
    )
    _date_order = models.Constraint(
        'CHECK(stated_start IS NULL OR stated_end IS NULL OR stated_end >= stated_start)',
        'The stated end date cannot precede the stated start date.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {
            'company_id', 'vessel_id', 'issuer_id', 'document_ref', 'edition',
            'source_reference', 'issued_on', 'stated_start', 'stated_end', 'scope_note',
        }
        if not self.env.user.has_group('mg_marine_insurance_register.group_filer'):
            raise AccessError(_('Only a designated insurance filer may record an edition.'))
        if (any(vals.keys() - allowed for vals in vals_list)
                or any(name.startswith('default_') and name[8:] not in allowed for name in self.env.context)):
            raise AccessError(_('Do not supply internal insurance register fields.'))
        defaults = self.default_get(sorted(allowed))
        rows = []
        for vals in vals_list:
            row = {**defaults, **vals}
            if row.get('company_id') not in self.env.companies.ids:
                raise AccessError(_('Select an enabled company.'))
            vessel = self.env['mg.vessel'].browse(row.get('vessel_id'))
            issuer = self.env['res.partner'].browse(row.get('issuer_id'))
            if not vessel or not issuer:
                raise ValidationError(_('Select a vessel and an issuer contact.'))
            vessel.check_access('read')
            issuer.check_access('read')
            if vessel.company_id.id != row['company_id']:
                raise ValidationError(_('The vessel and insurance edition must belong to the same company.'))
            for field in ('document_ref', 'edition', 'source_reference'):
                value = row.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise ValidationError(_('Complete the document reference, edition and archive reference.'))
                row[field] = value.strip()
            # Preserve the contact label at filing without depending on future contact edits.
            row['issuer_label'] = issuer.display_name
            rows.append(row)
        return super().create(rows)

    def write(self, vals):
        if vals:
            raise AccessError(_('Filed insurance editions cannot be edited. File a separate edition instead.'))
        return super().write(vals)

    def copy(self, default=None):
        raise AccessError(_('Filed insurance editions cannot be duplicated.'))

    @api.ondelete(at_uninstall=False)
    def _retain_insurance_editions(self):
        raise AccessError(_('Filed insurance editions cannot be deleted.'))

    def action_record_reference_review(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_marine_insurance_register.group_reviewer'):
            raise AccessError(_('Only a designated insurance reviewer may record a reference review.'))
        self.vessel_id.check_access('read')
        self.issuer_id.check_access('read')
        self._check_company(['vessel_id', 'issuer_id'])
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        if self.env.user == self.create_uid:
            raise AccessError(_('The filer cannot review their own insurance reference.'))
        if self.state != 'reviewed':
            super().write({
                'state': 'reviewed', 'reviewed_by_id': self.env.uid, 'reviewed_at': fields.Datetime.now(),
            })
        return True
