from datetime import timedelta

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain


class Company(models.Model):
    _inherit = 'res.company'

    mg_certificate_alert_days = fields.Integer(
        string='Certificate alert horizon (days)', required=True, default=30,
        help='Calendar days ahead of today included in the maritime control center. '
             'This is an alert horizon, not a legal validity or approval policy.')

    @api.constrains('mg_certificate_alert_days')
    def _check_mg_alert_horizon(self):
        for company in self:
            if company.mg_certificate_alert_days < 0:
                raise ValidationError(_('Certificate alert horizon cannot be negative.'))
            try:
                fields.Date.today() + timedelta(days=company.mg_certificate_alert_days)
            except OverflowError as exc:
                raise ValidationError(_('Certificate alert horizon must produce a valid calendar date.')) from exc

    @api.model_create_multi
    def create(self, vals_list):
        if any('mg_certificate_alert_days' in values for values in vals_list):
            if not self.env.user.has_group('base.group_system'):
                raise AccessError(_('Only a settings administrator may configure maritime alert horizons.'))
        return super().create(vals_list)

    def write(self, vals):
        if 'mg_certificate_alert_days' in vals and not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only a settings administrator may configure maritime alert horizons.'))
        return super().write(vals)


class MaritimeDashboard(models.AbstractModel):
    _name = 'mg.maritime.dashboard'
    _description = 'ACL-scoped Maritime Control Center'

    def _check_dashboard_access(self):
        if not self.env.user.has_group('mg_logistics_core.group_logistics_user'):
            raise AccessError(_('Maritime operations access is required.'))
        # No elevated reads. Model ACLs and record rules remain authoritative.
        for model in ('mg.vessel', 'mg.voyage', 'mg.vessel.certificate', 'mg.location'):
            self.env[model].check_access('read')

    def _report_companies(self, company_id=None):
        companies = self.env.companies
        if company_id is None:
            return companies
        if type(company_id) is not int or company_id not in companies.ids:
            raise AccessError(_('Select a company enabled in the Odoo company switcher.'))
        return companies.filtered(lambda company: company.id == company_id)

    def _dashboard_domains(self, now=None, company_id=None):
        self._check_dashboard_access()
        companies = self._report_companies(company_id)
        now = now or fields.Datetime.now()
        today = fields.Date.context_today(self)
        company_domain = [('company_id', 'in', companies.ids)]
        visible_vessels = self.env['mg.vessel'].search(company_domain + [('active', '=', True)])
        # A vessel-specific rule must also constrain derived counts and names.
        # Child models retain their own ACLs/rules in addition to this scope.
        vessel_scope = [('vessel_id', 'in', visible_vessels.ids)]
        fleet_scope = company_domain + [('active', '=', True)]
        voyage_scope = company_domain + vessel_scope
        certificate_scope = company_domain + vessel_scope
        scheduled = voyage_scope + [
            ('state', 'in', ['planned', 'pending', 'approved', 'ready']),
            ('actual_start', '=', False),
        ]
        due_domains = []
        outside_alert_domains = []
        for company in companies:
            end = today + timedelta(days=company.mg_certificate_alert_days)
            due_domains.append([
                ('company_id', '=', company.id), ('valid_until', '>=', fields.Date.to_string(today)),
                ('valid_until', '<=', fields.Date.to_string(end)),
            ] + vessel_scope)
            outside_alert_domains.append([
                ('company_id', '=', company.id),
                ('valid_until', '>', fields.Date.to_string(end)),
            ] + vessel_scope)
        return {
            'fleet': ('mg.vessel', fleet_scope),
            'available': ('mg.vessel', company_domain + [('active', '=', True), ('operational_state', '=', 'available')]),
            'executing': ('mg.voyage', company_domain + vessel_scope + [('state', 'in', ['in_progress', 'suspended'])]),
            'due': ('mg.vessel.certificate', list(Domain.OR(due_domains))),
            'expired': ('mg.vessel.certificate', company_domain + vessel_scope + [('valid_until', '<', fields.Date.to_string(today))]),
            'operating': ('mg.vessel', fleet_scope + [('operational_state', '=', 'operating')]),
            'maintenance': ('mg.vessel', fleet_scope + [('operational_state', '=', 'maintenance')]),
            'departures_week': ('mg.voyage', scheduled + [
                ('planned_start', '>=', now), ('planned_start', '<', now + timedelta(days=7)),
            ]),
            'late_departures': ('mg.voyage', scheduled + [('planned_start', '<', now)]),
            'ready_departures': ('mg.voyage', scheduled + [('state', '=', 'ready')]),
            'suspended': ('mg.voyage', voyage_scope + [('state', '=', 'suspended')]),
            'cert_outside_alert': ('mg.vessel.certificate', list(Domain.OR(outside_alert_domains))),
            'voyages': ('mg.voyage', voyage_scope),
            'ports': ('mg.location', company_domain + [('kind', 'in', ['port', 'terminal']), ('active', '=', True)]),
            'certificates': ('mg.vessel.certificate', certificate_scope),
        }

    @api.model
    def get_snapshot(self, company_id=None):
        """Return real current-session records only; never return financial data."""
        now = fields.Datetime.now()
        domains = self._dashboard_domains(now=now, company_id=company_id)
        today = fields.Date.context_today(self)
        companies = self._report_companies(company_id)
        vessels = self.env['mg.vessel']
        fleet_domain = domains['fleet'][1]
        fleet = vessels.search_count(fleet_domain)
        available = vessels.search_count(domains['available'][1])
        status_labels = dict(vessels._fields['operational_state']._description_selection(self.env))
        status = [{
            'key': key, 'label': status_labels.get(key, key),
            'count': count,
        } for key, count in vessels._read_group(fleet_domain, ['operational_state'], ['__count'])]
        upcoming_domain = domains['voyages'][1] + [
            ('state', 'in', ['planned', 'pending', 'approved', 'ready']),
            ('actual_start', '=', False),
            ('planned_start', '>=', fields.Datetime.to_string(now)),
        ]
        upcoming = self.env['mg.voyage'].search(upcoming_domain, order='planned_start, id', limit=6)
        # Read relation names through their own ACLs and record rules too.
        voyages = [{
            'id': voyage.id, 'name': voyage.name, 'vessel': voyage.vessel_id.display_name,
            'company': voyage.company_id.name, 'planned_start': fields.Datetime.to_string(voyage.planned_start),
            'state': dict(voyage._fields['state']._description_selection(self.env)).get(voyage.state, voyage.state),
        } for voyage in upcoming]
        return {
            'as_of': fields.Datetime.to_string(now), 'today': fields.Date.to_string(today),
            'company_options': [{'id': company.id, 'name': company.name} for company in self.env.companies],
            'companies': [{'id': company.id, 'name': company.name, 'alert_days': company.mg_certificate_alert_days}
                          for company in companies],
            'counts': dict(
                fleet=fleet, available=available, **{
                    key: self.env[domains[key][0]].search_count(domains[key][1])
                    for key in (
                        'executing', 'due', 'expired', 'operating', 'maintenance',
                        'departures_week', 'late_departures', 'ready_departures',
                        'suspended', 'cert_outside_alert',
                    )
                },
            ),
            'availability_percent': round(100 * available / fleet, 1) if fleet else None,
            'vessel_states': sorted(status, key=lambda item: item['label']),
            'upcoming_voyages': voyages,
            'attention': self._attention_preview(domains),
            'can_configure': self.env.user.has_group('base.group_system'),
        }

    def _attention_preview(self, domains):
        result = {}
        for key, date_field in (
            ('late_departures', 'planned_start'), ('expired', 'valid_until'), ('due', 'valid_until'),
        ):
            model, domain = domains[key]
            rows = self.env[model].search(domain, order=f'{date_field}, id', limit=4)
            result[key] = [{
                'id': row.id,
                'name': (row.name if key == 'late_departures' else row.display_name),
                'vessel': row.vessel_id.display_name,
                'company': row.company_id.name,
                'date': row[date_field],
            } for row in rows]
        return result

    @api.model
    def get_drilldown_action(self, metric, company_id=None):
        """Allowlisted drilldowns are still evaluated by the native target views."""
        domains = self._dashboard_domains(company_id=company_id)
        if metric not in domains:
            raise ValidationError(_('Unknown maritime workspace action.'))
        model, domain = domains[metric]
        labels = {
            'fleet': _('Vessel Register'), 'available': _('Available Vessels'),
            'executing': _('Voyages in Execution'), 'due': _('Certificates Due Soon'),
            'expired': _('Expired Certificates'), 'voyages': _('Voyage Control'),
            'ports': _('Ports and Terminals'), 'certificates': _('Vessel Certificates'),
            'operating': _('Vessels operating'),
            'maintenance': _('Vessels in maintenance'),
            'departures_week': _('Departures in the next 7 days'),
            'late_departures': _('Overdue departures'),
            'ready_departures': _('Voyages marked ready'),
            'suspended': _('Suspended voyages'),
            'cert_outside_alert': _('Certificates beyond alert window'),
        }
        return {'type': 'ir.actions.act_window', 'name': labels[metric],
                'res_model': model, 'view_mode': 'list,form',
                'views': [(False, 'list'), (False, 'form')], 'domain': domain,
                'context': {'allowed_company_ids': self.env.companies.ids}}

    @api.model
    def get_configuration_action(self):
        self._check_dashboard_access()
        if not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only a settings administrator may configure maritime alert horizons.'))
        self.env.company.check_access('write')
        return {'type': 'ir.actions.act_window', 'name': _('Maritime Company Settings'),
                'res_model': 'res.company', 'res_id': self.env.company.id, 'view_mode': 'form',
                'views': [(self.env.ref('mg_maritime_dashboard.company_alert_form').id, 'form')],
                'target': 'current'}
