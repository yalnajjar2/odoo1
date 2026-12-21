from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, LockError, UserError, ValidationError
from odoo.tools.float_utils import float_compare


class Company(models.Model):
    _inherit = 'res.company'

    mg_address_license_category_id = fields.Many2one(
        'mg.driver.license.category', string='Address trip license category',
        ondelete='restrict', groups='base.group_system',
        help='Company policy for this pilot. It is not derived from a predefined route.')

    @api.constrains('mg_address_license_category_id')
    def _check_mg_address_license_company(self):
        for company in self:
            category = company.mg_address_license_category_id
            if category and category.company_id != company:
                raise ValidationError(_('Set an address trip license category belonging to this company.'))


class Trip(models.Model):
    _inherit = 'mg.transport.trip'

    def _mg_precheck_scope(self, *, assigned=False):
        self.ensure_one()
        self.check_access('read')
        if not all(self.env.user.has_group(g) for g in (
                'mg_land_transport.group_transport_manager', 'stock.group_stock_user', 'fleet.fleet_group_user')):
            raise AccessError(_('The fleet precheck requires Transport management, Fleet and Inventory access.'))
        if not self.mg_dispatch_plan_id or self.state != ('assigned' if assigned else 'draft'):
            raise ValidationError(_('Run this precheck on an address-based trip draft.') if not assigned
                                  else _('An assigned address trip is required.'))
        self.mg_dispatch_plan_id._mg_trip_draft_scope()
        (self.vehicle_id | self.trailer_id).check_access('read')
        self.driver_id.check_access('read')

    def _mg_fleet_findings(self, *, assigned=False):
        self._mg_precheck_scope(assigned=assigned)
        plan = self.mg_dispatch_plan_id
        assets = self.vehicle_id | self.trailer_id
        driver = self.driver_id
        issues = {}
        try:
            plan._mg_validate_for_native_draft()
        except LockError:
            raise  # An occupied row is temporary, not a failed business check.
        except AccessError:
            raise  # Do not hide source access failures in a check result.
        except UserError:
            issues['source'] = _('The route, loading evidence, destination receipt or approval is no longer current.')
        now = fields.Datetime.now()
        start, end = self.planned_start, self.planned_end
        if not start or not end or end <= start or end <= now:
            issues['schedule'] = _('Set a valid window ending in the future.')
        local = self.with_context(tz=self.company_id.partner_id.tz or 'UTC')
        end_date = max(fields.Date.context_today(local), fields.Datetime.context_timestamp(local, end or now).date())

        if (not self.vehicle_id or self.vehicle_id.mg_is_trailer or self.vehicle_id == self.trailer_id
                or (self.trailer_id and not self.trailer_id.mg_is_trailer)
                or any(asset.company_id != self.company_id for asset in assets)
                or not driver or driver.company_id != self.company_id):
            issues['company'] = _('Use a company truck, a separate company trailer if needed, and a company driver.')
        if any(not asset.active or asset.mg_readiness != 'ready' for asset in assets):
            issues['asset_status'] = _('A truck or trailer is not marked ready.')
        if any(not asset.mg_permit_expiry or asset.mg_permit_expiry < end_date for asset in assets):
            issues['permit'] = _('A truck or trailer permit is missing or expires before the planned trip ends.')
        if (not driver.active or not driver.available or not driver.license_expiry or driver.license_expiry < end_date):
            issues['driver'] = _('The driver is unavailable or the license expires before the planned trip ends.')

        # Read only the policy identifier; do not expose settings to operators.
        category = self.company_id.sudo().mg_address_license_category_id
        if not category or category.company_id != self.company_id:
            issues['policy'] = _('Configure the company license category for address trips.')
        elif category.id not in driver.license_category_ids.ids:
            issues['category'] = _('The driver does not hold the configured license category.')

        weight = plan.payload_kg
        if plan.weight_state != 'stock_mass' or not isfinite(weight) or weight <= 0:
            issues['weight_evidence'] = _('Verified loading weight is missing.')
        elif any(not asset.mg_max_weight_kg or weight > asset.mg_max_weight_kg for asset in assets):
            issues['payload'] = _('The load exceeds a recorded payload limit, or the limit is missing.')
        if any(not isfinite(asset.mg_max_volume_m3) or asset.mg_max_volume_m3 <= 0 for asset in assets):
            issues['volume_limit'] = _('Record a positive cargo volume limit for the truck and trailer.')

        if start and end and start < end and self._mg_fleet_has_resource_conflict(assets, driver):
            issues['overlap'] = _('At least one selected resource is assigned or operating on another trip.')
        return issues

    def _mg_fleet_has_resource_conflict(self, assets, driver):
        self.ensure_one()
        if not (assets or driver):
            return False
        # Bound to the resources and company the operator can already read; return a Boolean only.
        return bool(self.sudo().search_count([
            ('company_id', '=', self.company_id.id), ('id', '!=', self.id),
            '|', ('state', '=', 'in_progress'),
                 '&', '&', ('state', '=', 'assigned'),
                 ('planned_start', '<', self.planned_end), ('planned_end', '>', self.planned_start),
            '|', '|', ('vehicle_id', 'in', assets.ids), ('trailer_id', 'in', assets.ids), ('driver_id', '=', driver.id),
        ], limit=1))

    def action_mg_open_fleet_precheck(self):
        self.ensure_one()
        issues = self._mg_fleet_findings()
        volume = None if 'source' in issues else self._mg_volume_evidence()
        if volume is not None:
            assets = self.vehicle_id | self.trailer_id
            if any(isfinite(asset.mg_max_volume_m3) and asset.mg_max_volume_m3 > 0
                   and float_compare(volume, asset.mg_max_volume_m3, precision_digits=6) > 0 for asset in assets):
                issues['volume_capacity'] = _('Verified cargo volume exceeds a recorded capacity.')
        wizard = self.env['mg.address.fleet.precheck']._mg_create_report(self, issues, volume)
        return {'type': 'ir.actions.act_window', 'name': _('Address trip fleet precheck'),
                'res_model': wizard._name, 'res_id': wizard.id, 'view_mode': 'form', 'target': 'new'}


class FleetPrecheck(models.TransientModel):
    _name = 'mg.address.fleet.precheck'
    _description = 'Address Trip Fleet Precheck'

    trip_id = fields.Many2one('mg.transport.trip', string='Native trip draft', required=True,
                              readonly=True, ondelete='cascade')
    checked_at = fields.Datetime(string='Time checked', readonly=True)
    result = fields.Selection([('blocked', 'Issues found'), ('partial', 'Checks passed; volume unverified'),
                               ('advisory', 'Checks passed; no dispatch authorization')],
                              readonly=True)
    volume_verified = fields.Boolean(string='Cargo volume verified', readonly=True)
    volume_m3 = fields.Float(string='Verified volume (m³)', digits=(16, 6), readonly=True)
    findings = fields.Text(string='Findings', readonly=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Open the precheck from its native trip draft.'))

    def write(self, vals):
        raise AccessError(_('Rerun the precheck instead of editing its result.'))

    @api.model
    def _mg_create_report(self, trip, issues, volume=None):
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        messages = list(issues.values())
        if volume is None:
            messages.append(_('Cargo volume is not yet verified.'))
        messages.append(_('This precheck neither reserves resources nor permits departure.'))
        return super(FleetPrecheck, self.with_context(clean)).create({
            'trip_id': trip.id, 'checked_at': fields.Datetime.now(), 'result': 'blocked' if issues else ('partial' if volume is None else 'advisory'),
            'volume_verified': volume is not None, 'volume_m3': volume or 0.0,
            'findings': '\n'.join(messages),
        })
