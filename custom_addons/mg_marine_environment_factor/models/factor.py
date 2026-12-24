from decimal import Decimal, InvalidOperation

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class MaritimeEnvironmentalFactor(models.Model):
    _name = 'mg.marine.environment.factor'
    _description = 'Maritime Environmental Factor Edition'
    _rec_name = 'code'
    _order = 'code, edition, id'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, index=True,
                                default=lambda self: self.env.company, ondelete='restrict')
    code = fields.Char(string='Factor reference code', required=True, index=True)
    edition = fields.Char(string='Factor edition', required=True)
    indicator = fields.Char(string='Reported indicator', required=True)
    source_reference = fields.Char(string='Source citation and section', required=True)
    scope_notes = fields.Text(string='Documented factor scope', required=True)
    observed_from = fields.Date(string='Start date stated by source')
    observed_to = fields.Date(string='End date stated by source')
    product_id = fields.Many2one('product.product', string='Referenced fuel product',
                                 check_company=True, ondelete='restrict')
    result_uom_id = fields.Many2one('uom.uom', string='Numerator unit', required=True, ondelete='restrict')
    basis_uom_id = fields.Many2one('uom.uom', string='Denominator unit', required=True, ondelete='restrict')
    coefficient = fields.Char(string='Factor value per one denominator unit', required=True)
    state = fields.Selection([
        ('filed', 'Filed factor edition'), ('reviewed', 'Source reviewed'),
    ], string='Source review status', default='filed', required=True, readonly=True)
    reviewed_by_id = fields.Many2one('res.users', string='Source reviewed by',
                                     readonly=True, ondelete='restrict')
    reviewed_at = fields.Datetime(string='Source review time', readonly=True)
    _edition_unique = models.Constraint(
        'UNIQUE(company_id, code, edition)', 'This factor edition already exists for the company.',
    )
    _valid_dates = models.Constraint(
        'CHECK(observed_from IS NULL OR observed_to IS NULL OR observed_to >= observed_from)',
        'The source end date cannot precede its start date.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {
            'company_id', 'code', 'edition', 'indicator', 'source_reference', 'scope_notes', 'observed_from',
            'observed_to', 'product_id', 'result_uom_id', 'basis_uom_id', 'coefficient',
        }
        if (not self.env.user.has_group('mg_marine_environment_factor.group_filer')
                or not self.env.user.has_group('mg_logistics_core.group_logistics_user')):
            raise AccessError(_('Only a designated environmental filer may register an edition.'))
        if (any(values.keys() - allowed for values in vals_list)
                or any(name.startswith('default_') and name[8:] not in allowed for name in self.env.context)):
            raise AccessError(_('Do not supply internal environmental register fields.'))
        defaults = self.default_get(sorted(allowed))
        rows = []
        for vals in vals_list:
            row = {**defaults, **vals}
            if row.get('company_id') not in self.env.companies.ids:
                raise AccessError(_('Select an enabled company.'))
            for field in ('code', 'edition', 'indicator', 'source_reference', 'scope_notes'):
                value = row.get(field)
                if not isinstance(value, str) or not value.strip():
                    raise ValidationError(_('Complete the factor identity, indicator, citation and scope.'))
                row[field] = value.strip()
            row['code'] = row['code'].upper()
            for field in ('result_uom_id', 'basis_uom_id'):
                unit = self.env['uom.uom'].browse(row.get(field)).exists()
                if not unit:
                    raise ValidationError(_('Select explicit numerator and denominator units.'))
                unit.check_access('read')
                if not unit.active:
                    raise ValidationError(_('File new editions using active units of measure.'))
            if row.get('product_id'):
                self.env['product.product'].browse(row['product_id']).check_access('read')
            try:
                coefficient = Decimal(str(row.get('coefficient')))
                valid = (coefficient.is_finite() and 0 < coefficient < 10**12
                         and coefficient == coefficient.quantize(Decimal('0.000000000001')))
            except InvalidOperation:
                valid = False
            if not valid:
                raise ValidationError(_('Enter a positive finite factor below one trillion with at most 12 decimal places.'))
            row['coefficient'] = format(coefficient.normalize(), 'f')
            rows.append(row)
        return super().create(rows)

    def write(self, vals):
        if vals:
            raise AccessError(_('Filed factor editions cannot be edited. File a separate edition instead.'))
        return super().write(vals)

    def copy(self, default=None):
        raise AccessError(_('Filed factor editions cannot be duplicated.'))

    @api.ondelete(at_uninstall=False)
    def _retain_factor_editions(self):
        raise AccessError(_('Filed factor editions cannot be deleted.'))

    def action_record_source_review(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_marine_environment_factor.group_reviewer'):
            raise AccessError(_('Only a designated environmental reviewer may document a source review.'))
        (self.basis_uom_id | self.result_uom_id).check_access('read')
        self.product_id.check_access('read')
        self._check_company(['product_id'])
        self.lock_for_update()
        self.invalidate_recordset(['state'])
        if self.env.user == self.create_uid:
            raise AccessError(_('The filer cannot review their own factor source.'))
        if self.state != 'reviewed':
            super().write({
                'state': 'reviewed', 'reviewed_by_id': self.env.uid, 'reviewed_at': fields.Datetime.now(),
            })
        return True
