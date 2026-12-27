from odoo import _, fields, models
from odoo.exceptions import AccessError


class Voyage(models.Model):
    _inherit = 'mg.voyage'

    def _mg_package_open_evidence(self, model, label, domain):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        target = self.env[model]
        target.check_access('read')
        if self.company_id not in self.env.companies:
            raise AccessError(_('This voyage is not in an enabled company.'))
        return {
            'type': 'ir.actions.act_window', 'name': label, 'res_model': model,
            'view_mode': 'list,form', 'views': [(False, 'list'), (False, 'form')],
            'domain': [('company_id', '=', self.company_id.id)] + domain,
            'context': {'create': False, 'edit': False, 'delete': False},
            'target': 'current',
        }

    def action_mg_release_port_calls(self):
        self.ensure_one()
        return self._mg_package_open_evidence('mg.voyage.port.call', _('Port calls'),
                                              [('voyage_id', '=', self.id)])

    def action_mg_release_agency(self):
        self.ensure_one()
        return self._mg_package_open_evidence('mg.port.agency.appointment', _('Appointed port agents'),
                                              [('voyage_id', '=', self.id)])

    def action_mg_release_estimated_port_cost(self):
        self.ensure_one()
        return self._mg_package_open_evidence('mg.port.pda', _('Pro forma disbursement accounts (PDA)'),
                                              [('port_call_id.voyage_id', '=', self.id)])

    def action_mg_release_final_port_cost(self):
        self.ensure_one()
        return self._mg_package_open_evidence('mg.port.fda', _('Final disbursement accounts (FDA)'),
                                              [('port_call_id.voyage_id', '=', self.id)])

    def action_mg_release_posted_port_references(self):
        self.ensure_one()
        return self._mg_package_open_evidence('mg.port.invoice.reference', _('References to posted supplier bills'),
                                              [('fda_id.port_call_id.voyage_id', '=', self.id),
                                               ('invoice_id.state', '=', 'posted')])

    def action_mg_release_bunker(self):
        self.ensure_one()
        return self._mg_package_open_evidence('mg.bunker.reading', _('Voyage bunker readings'),
                                              [('voyage_id', '=', self.id)])

    def action_mg_release_crew_assignments(self):
        self.ensure_one()
        self.check_access('read')
        return self._mg_package_open_evidence(
            'mg.vessel.crew.assignment', _('Crew assignments during the voyage'),
            [('vessel_id', '=', self.vessel_id.id),
             ('date_start', '<=', fields.Date.to_date(self.actual_end or self.planned_end)),
             '|', ('date_end', '=', False),
             ('date_end', '>=', fields.Date.to_date(self.actual_start or self.planned_start))])

    def action_mg_release_documents(self):
        self.ensure_one()
        return self._mg_package_open_evidence('mg.maritime.document', _('Voyage documents'),
                                              [('voyage_id', '=', self.id)])


    def action_mg_release_tallies(self):
        self.ensure_one()
        return self._mg_package_open_evidence(
            'mg.cargo.tally', _('Loading and discharge tallies'),
            [('voyage_id', '=', self.id)])

    def action_mg_release_shipments(self):
        self.ensure_one()
        self.check_access('read')
        self.vessel_id.check_access('read')
        allocations = self.env['mg.voyage.cargo'].search([
            ('voyage_id', '=', self.id), ('company_id', '=', self.company_id.id)])
        shipments = self.env['mg.shipment'].search([
            ('id', 'in', allocations.shipment_id.ids), ('company_id', '=', self.company_id.id)])
        return self._mg_package_open_evidence(
            'mg.shipment', _('Linked shipments'), [('id', 'in', shipments.ids)])
