from odoo import models


class VoyageExceptionReport(models.AbstractModel):
    _name = 'report.mg_voyage_exception_kpis.voyage_exception_report'
    _description = 'Voyage exception report'

    def _get_report_values(self, docids, data=None):
        voyages = self.env['mg.voyage'].browse(docids)
        voyages.check_access('read')
        shipment_model = self.env['mg.shipment']
        sections = []
        for voyage in voyages:
            open_domain = voyage._mg_kpi_shipments('open')['domain']
            control_domain = voyage._mg_kpi_shipments('uncontrolled')['domain']
            open_shipments = shipment_model.search(open_domain, order='id')
            uncontrolled = shipment_model.search(control_domain, order='id')
            sections.append({
                'voyage': voyage,
                'open_shipments': open_shipments,
                'uncontrolled': uncontrolled,
            })
        return {'doc_ids': docids, 'doc_model': voyages._name, 'docs': voyages,
                'sections': sections}
