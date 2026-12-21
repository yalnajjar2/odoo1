from datetime import date

from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged

from odoo.addons.mg_sale_address_transport.tests import test_predeparture_native


@tagged('post_install', '-at_install')
class TestRoadPricingReview(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.actor = new_test_user(e, login='test_pricing_manager', groups='mg_land_transport.group_transport_manager')
        cls.customer = e['res.partner'].create({'name': 'TEST freight account', 'is_company': True})
        cls.child = e['res.partner'].create({'name': 'TEST delivery party', 'parent_id': cls.customer.id})
        cls.rules = e['mg.road.pricing.rule.review'].with_user(cls.actor)
        cls.simulations = e['mg.road.pricing.simulation'].with_user(cls.actor)
        cls.origin, cls.destination = e['res.country.state'].create([
            {'country_id': e.ref('base.ye').id, 'name': 'TEST loading zone', 'code': 'PR1'},
            {'country_id': e.ref('base.ye').id, 'name': 'TEST delivery zone', 'code': 'PR2'},
        ])
        cls.common = {'company_id': e.company.id, 'currency_id': e.ref('base.USD').id,
                      'origin_id': cls.origin.id, 'destination_id': cls.destination.id}
        cls.day = date(2026, 12, 21)

    def rule(self, **overrides):
        return self.rules.create({**self.common, 'name': 'TEST price only', 'method': 'fixed',
                                  'fixed_amount': 400, 'valid_from': self.day, 'valid_until': self.day,
                                  **overrides})

    def simulation(self, **overrides):
        return self.simulations.create({**self.common, 'price_date': self.day, **overrides})

    def test_contract_priority_and_preservation_of_core_documents(self):
        self.rule()
        contract = self.rule(customer_id=self.customer.id, fixed_amount=380)
        e = self.env
        native = ['sale.order', 'purchase.order', 'stock.move', 'account.move',
                  'mg.road.trip.fare', 'mg.address.zone.tariff']
        before = {m: e[m].search_count([]) for m in native}
        sim = self.simulation(customer_id=self.child.id)
        sim.action_simulate()
        self.assertEqual(sim.result_rule_id, contract)
        self.assertEqual(sim.result_amount, 380)
        self.assertEqual(before, {m: e[m].search_count([]) for m in native})
        contract.active = False
        sim.action_simulate()
        self.assertEqual(sim.result_amount, 400)

    def test_overlap_missing_reverse_currency_and_expired_rate_fail_closed(self):
        self.rule()
        duplicate = self.rule(fixed_amount=390)
        with self.assertRaisesRegex(UserError, 'قواعد متعارضة'):
            self.simulation().action_simulate()
        duplicate.active = False
        for values in (
            {'origin_id': self.destination.id, 'destination_id': self.origin.id},
            {'currency_id': self.env.ref('base.SAR').id},
            {'price_date': date(2026, 12, 22)},
        ):
            with self.assertRaisesRegex(UserError, 'قاعدة سارية'):
                self.simulation(**values).action_simulate()

    def test_cost_margin_is_percent_of_revenue_with_single_trip_extras(self):
        rule = self.rule(method='cost_margin', fixed_amount=0, target_margin_pct=20, floor_margin_pct=10)
        sim = self.simulation(cost_known=True, trip_cost=320, other_service_amount=30)
        sim.action_simulate()
        self.assertEqual(sim.result_rule_id, rule)
        self.assertEqual(sim.result_base, 400)
        self.assertEqual(sim.result_amount, 430)
        self.assertEqual(sim.result_state, 'pass')
        sim.trip_cost = 337
        self.assertEqual(sim.result_state, 'uncomputed')
        self.assertFalse(sim.result_rule_id)
        with self.assertRaises(AccessError):
            sim.result_amount = 1
        with self.assertRaises(UserError):
            self.simulation().action_simulate()

    def test_tariff_below_margin_is_flagged_not_silently_increased(self):
        self.rule(fixed_amount=390, floor_margin_pct=20)
        sim = self.simulation(cost_known=True, trip_cost=320)
        sim.action_simulate()
        self.assertEqual(sim.result_amount, 390)
        self.assertEqual(sim.result_floor, 400)
        self.assertEqual(sim.result_state, 'review')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.rule(floor_margin_pct=100)

    def test_distance_requires_road_input_and_respects_company(self):
        self.rule(method='distance', fixed_amount=150, km_rate=2, min_amount=300)
        with self.assertRaisesRegex(UserError, 'مسافة طريق موجبة'):
            self.simulation().action_simulate()
        sim = self.simulation(road_km=180)
        sim.action_simulate()
        self.assertEqual(sim.result_amount, 510)
        other = self.env['res.company'].create({'name': 'TEST other price company'})
        self.actor.write({'company_ids': [Command.link(other.id)]})
        other_sim = self.simulations.with_context(allowed_company_ids=[other.id]).create({
            **self.common, 'company_id': other.id, 'price_date': self.day,
        })
        with self.assertRaisesRegex(UserError, 'قاعدة سارية'):
            other_sim.with_context(allowed_company_ids=[other.id]).action_simulate()

@tagged('post_install', '-at_install')
class TestSimulationNativeSources(test_predeparture_native.TestNativeLoadBeforeDelivery):

    def test_existing_fare_opens_comparison_without_repricing(self):
        super().test_two_internal_load_batches_leave_customer_delivery_unvalidated()

    def _assert_readiness_without_reservation(self, quote, manager, ship_to, country):
        self.assertEqual(quote.amount, 125)
        ctx = quote.action_open_pricing_review()['context']
        self.assertEqual(ctx['default_customer_id'], ship_to.commercial_partner_id.id)
        self.assertEqual(ctx['default_currency_id'], quote.currency_id.id)
        self.assertEqual(ctx['default_origin_id'], quote.origin_id.id)
        self.assertEqual(ctx['default_destination_id'], quote.destination_id.id)
        wizard = self.env['mg.road.pricing.simulation'].with_user(manager).with_context(ctx)
        simulation = wizard.create({})
        self.assertFalse(simulation.result_rule_id)
        with self.assertRaises(UserError):
            simulation.action_simulate()
        self.assertEqual(quote.amount, 125)
        self.assertEqual(quote.state, 'quoted')
        self.assertFalse(quote.order_ids.invoice_id)
