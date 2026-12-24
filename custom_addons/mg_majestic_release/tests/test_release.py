from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import tagged
from odoo.addons.mg_port_agency.tests.test_agency import TestAgency


@tagged('post_install', '-at_install')
class TestMajesticRelease(TestAgency):

    def test_native_port_flow_is_linked_and_read_only(self):
        fda = self._fda(approve=True)
        other_fda = self._fda(approve=True)
        bill = self._native_bill()
        match = self._bill_reference(fda, bill)
        self._as(fda, self.manager).action_record_accounting_review('Verified original port bill')
        self._as(fda, self.manager).action_close()
        voyage = self._as(fda.port_call_id.voyage_id, self.manager)
        fuel = self.env['product.product'].create({
            'name': 'Release synthetic fuel', 'uom_id': self.env.ref('uom.product_uom_kgm').id,
        })
        tank = self._as(self.env['mg.bunker.tank'], self.manager).create({
            'vessel_id': voyage.vessel_id.id, 'code': 'RC-SYNTHETIC-TANK', 'name': 'Synthetic tank',
            'product_id': fuel.id, 'capacity': 100,
            'uom_id': self.env.ref('uom.product_uom_kgm').id,
            'specification_reference': 'Isolated synthetic fuel drawing',
        })
        reading = self._as(self.env['mg.bunker.reading'], self.manager).create({
            'tank_id': tank.id, 'voyage_id': voyage.id, 'client_reference': str(uuid4()),
            'observed_at': fields.Datetime.now(), 'quantity': 37,
        })
        self.assertEqual(reading.voyage_id, voyage)
        finance = [
            ('action_mg_release_bunker', reading),
            ('action_mg_release_port_calls', fda.port_call_id),
            ('action_mg_release_agency', fda.appointment_id),
            ('action_mg_release_estimated_port_cost', fda.pda_id),
            ('action_mg_release_final_port_cost', fda),
            ('action_mg_release_posted_port_references', match),
        ]
        before = self.env['account.move'].search_count([])
        for action, expected in finance:
            result = getattr(voyage, action)()
            self.assertEqual(result['res_model'], expected._name)
            self.assertEqual(self._as(self.env[expected._name], self.manager).search(result['domain']), expected)
            self.assertFalse(any(result['context'][key] for key in ('create','edit','delete')))
        self.assertNotEqual(fda.port_call_id.voyage_id, other_fda.port_call_id.voyage_id)
        self.assertEqual(match.invoice_id, bill)
        self.assertEqual(bill.state, 'posted')
        self.assertFalse(fda.review_ids.snapshot['bank_execution_certified'])
        self.assertEqual(self.env['account.move'].search_count([]), before)

    def test_navigation_never_grants_other_vessel_or_anonymous_access(self):
        voyage = self._voyage(with_cargo=False)
        functions = ('action_mg_release_port_calls', 'action_mg_release_agency',
                     'action_mg_release_estimated_port_cost', 'action_mg_release_final_port_cost',
                     'action_mg_release_posted_port_references', 'action_mg_release_documents',
                     'action_mg_release_crew_assignments', 'action_mg_release_bunker')
        for name in functions:
            with self.assertRaises(AccessError), self.cr.savepoint():
                getattr(voyage.with_user(self.env.ref('base.public_user')), name)()
