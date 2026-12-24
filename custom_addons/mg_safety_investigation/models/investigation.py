from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class SafetyFiledRecord(models.AbstractModel):
    _name = 'mg.safety.filed.record'
    _description = 'Immutable internal safety evidence'

    def _prepare_submission(self, vals_list, keys):
        if any(key.startswith('default_') and key[8:] not in keys for key in self.env.context):
            raise AccessError(_('Do not supply internal evidence fields.'))
        if any(values.keys() - keys for values in vals_list):
            raise AccessError(_('Do not supply internal evidence fields.'))
        defaults = self.default_get(sorted(keys))
        return [{**defaults, **values} for values in vals_list]

    def _required_text(self, values, keys):
        if not all(isinstance(values.get(key), str) and values[key].strip() for key in keys):
            raise ValidationError(_('Complete all evidence fields before filing.'))

    def write(self, vals):
        if vals:
            raise AccessError(_('Filed investigation evidence cannot be edited.'))
        return super().write(vals)

    def _write_workflow(self, vals):
        return super().write(vals)

    def copy(self, default=None):
        raise AccessError(_('Filed investigation evidence cannot be duplicated.'))

    @api.ondelete(at_uninstall=False)
    def _retain_evidence(self):
        raise AccessError(_('Filed investigation evidence cannot be deleted.'))


class SafetyInvestigation(models.Model):
    _name = 'mg.safety.investigation'
    _description = 'Maritime Safety Investigation'
    _inherit = 'mg.safety.filed.record'
    _order = 'id desc'

    name = fields.Char(string='Investigation summary', required=True)
    event_id = fields.Many2one('mg.marine.safety.event', string='Original safety report',
                               required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one(related='event_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='event_id.vessel_id', store=True, index=True)
    findings = fields.Text(string='Findings', required=True)
    contributing_factors = fields.Text(string='Contributing factors', required=True)
    action_ids = fields.One2many('mg.safety.corrective.action', 'investigation_id', string='Corrective actions')
    _unique_event = models.Constraint('UNIQUE(event_id)', 'An investigation already exists for this report.')

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group('mg_safety_investigation.group_investigator'):
            raise AccessError(_('Only a designated safety investigator may file evidence.'))
        rows = self._prepare_submission(vals_list, {'name', 'event_id', 'findings', 'contributing_factors'})
        for vals in rows:
            self._required_text(vals, ('name', 'findings', 'contributing_factors'))
            event = self.env['mg.marine.safety.event'].browse(vals.get('event_id'))
            if not event:
                raise ValidationError(_('Select the original safety report.'))
            event.check_access('read')
            if event.state != 'acknowledged':
                raise ValidationError(_('Confirm receipt of the report before filing its investigation.'))
        return super().create(rows)


class CorrectiveAction(models.Model):
    _name = 'mg.safety.corrective.action'
    _description = 'Maritime Corrective Action'
    _inherit = 'mg.safety.filed.record'
    _order = 'implemented_at desc, id desc'

    name = fields.Char(string='Corrective action', required=True)
    investigation_id = fields.Many2one('mg.safety.investigation', required=True, index=True, ondelete='restrict')
    company_id = fields.Many2one(related='investigation_id.company_id', store=True, index=True)
    vessel_id = fields.Many2one(related='investigation_id.vessel_id', store=True, index=True)
    implemented_at = fields.Datetime(string='Implementation time', required=True)
    evidence_ref = fields.Char(string='Implementation reference', required=True)
    implementation = fields.Text(string='Implementation evidence', required=True)
    verified_by_id = fields.Many2one('res.users', string='Verified by', readonly=True, ondelete='restrict')
    verified_at = fields.Datetime(string='Verification time', readonly=True)
    _unique_reference = models.Constraint(
        'UNIQUE(investigation_id, evidence_ref)', 'This implementation reference is already used in the investigation.',
    )

    @api.model_create_multi
    def create(self, vals_list):
        if not self.env.user.has_group('mg_safety_investigation.group_investigator'):
            raise AccessError(_('Only a designated safety investigator may file evidence.'))
        rows = self._prepare_submission(vals_list, {
            'name', 'investigation_id', 'implemented_at', 'evidence_ref', 'implementation',
        })
        for vals in rows:
            self._required_text(vals, ('name', 'evidence_ref', 'implementation'))
            case = self.env['mg.safety.investigation'].browse(vals.get('investigation_id'))
            if not case:
                raise ValidationError(_('Select the original investigation.'))
            case.check_access('read')
            case.event_id.check_access('read')
            implemented = fields.Datetime.to_datetime(vals.get('implemented_at'))
            if not implemented or not case.event_id.occurred_at <= implemented <= fields.Datetime.now():
                raise ValidationError(_('Implementation time must be between the occurrence and the current time.'))
            vals['evidence_ref'] = vals['evidence_ref'].strip()
        return super().create(rows)

    def action_verify_implementation(self):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_safety_investigation.group_verifier'):
            raise AccessError(_('Only a designated safety verifier may verify implementation.'))
        case = self.investigation_id
        case.check_access('read')
        case.event_id.check_access('read')
        self.lock_for_update()
        self.invalidate_recordset(['verified_by_id'])
        if self.env.user in (self.create_uid | case.create_uid | case.event_id.create_uid):
            raise AccessError(_('The reporter, investigator and action recorder cannot verify this implementation.'))
        if not self.verified_by_id:
            self._record_verification()
        return True

    def _record_verification(self):
        # Enter the ORM directly from this typed private workflow, never through a caller flag.
        self._write_workflow({
            'verified_by_id': self.env.uid, 'verified_at': fields.Datetime.now(),
        })
