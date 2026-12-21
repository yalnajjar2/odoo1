from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_internal_dispatch_plan.tests import test_plan


@tagged('post_install', '-at_install')
class TestAddressFleetPrecheck(test_plan.TestInternalDispatchPlan):

    def test_internal_plan_and_draft_without_fare_or_financial_side_effects(self):
        trip, destination = self._make_internal_draft()
        e = self.env
        truck = trip.vehicle_id.sudo()
        driver = trip.driver_id.sudo()
        company = trip.company_id
        today = fields.Date.today()
        cat = e['mg.driver.license.category'].create({
            'company_id': company.id, 'name': 'Synthetic heavy category', 'code':'SYNTH-FLEET',
        })
        truck.write({'mg_readiness':'ready','mg_max_weight_kg':35000,'mg_max_volume_m3':50,
                     'mg_permit_expiry':today+timedelta(days=30)})
        driver.write({'available':True,'license_expiry':today+timedelta(days=30),
                      'license_category_ids':[Command.set(cat.ids)]})
        self.assertIn('policy', trip._mg_fleet_findings())
        company.sudo().mg_address_license_category_id = cat
        self.assertFalse(trip._mg_fleet_findings())
        revision = (truck.mg_dispatch_revision, driver.dispatch_revision)
        report = e['mg.address.fleet.precheck'].with_user(trip.env.user).browse(
            trip.action_mg_open_fleet_precheck()['res_id'])
        self.assertEqual(report.result, 'partial')
        self.assertIn('volume is not yet verified', report.findings)
        self.assertEqual((truck.mg_dispatch_revision, driver.dispatch_revision), revision)
        with self.assertRaises(AccessError):
            report.write({'result': 'partial'})
        with self.assertRaises(ValidationError):
            trip.action_assign()

        truck.mg_permit_expiry = today - timedelta(days=1)
        truck.mg_max_weight_kg = 34999
        driver.license_expiry = today - timedelta(days=1)
        driver.license_category_ids = [Command.clear()]
        issues = trip._mg_fleet_findings()
        self.assertTrue({'permit', 'payload', 'driver', 'category'} <= set(issues))
        blocked = report.browse(trip.action_mg_open_fleet_precheck()['res_id'])
        self.assertEqual(blocked.result, 'blocked')
        with self.cr.savepoint():
            destination.street = 'Synthetic destination changed after the draft'
            self.assertIn('source', trip._mg_fleet_findings())

        origin, end = e['mg.location'].create([{
            'name': code,'code':code,'kind':'warehouse','country_id':e.ref('base.ye').id,
        } for code in ('SYN-FLEET-1','SYN-FLEET-2')])
        route = e['mg.transport.route'].create({'company_id':company.id,'name':'Synthetic legacy assignment',
            'origin_id':origin.id,'destination_id':end.id,'distance_km':5,'required_license_category_id':cat.id})
        concurrent = e['mg.transport.trip'].with_user(trip.env.user).create({
            'route_id':route.id,'company_id':company.id,'vehicle_id':truck.id,'driver_id':driver.id,
            'planned_start':trip.planned_start+timedelta(hours=1),'planned_end':trip.planned_end,
        })
        # Create an occupied state as a fixture, without dispatching or departing.
        concurrent._change_state('assigned', ['draft'])
        self.assertIn('overlap', trip._mg_fleet_findings())
        self.assertEqual(trip.state, 'draft')
        self.assertFalse(trip.actual_start)
        self.assertEqual((truck.mg_dispatch_revision, driver.dispatch_revision), revision)

    def test_intact_package_independent_review_capacity_and_withdrawal(self):
        trip, _destination = self._make_internal_draft(packaged=True)
        e = self.env
        from odoo.tests import new_test_user

        group = e.ref('mg_address_fleet_precheck.group_package_volume')
        trip.env.user.sudo().group_ids = [Command.link(group.id)]
        reviewer = new_test_user(e, login='synthetic_package_review',
                                 groups=group.get_external_id()[group.id] + ',stock.group_stock_manager,mg_land_transport.group_transport_manager,fleet.fleet_group_user')
        picking = trip.mg_plan_picking_ids
        package = picking.move_line_ids.package_id
        self.assertTrue(package)
        evidence = e['mg.address.package.volume'].with_user(trip.env.user)
        vals = {'trip_id': trip.id, 'picking_id': picking.id, 'package_id': package.id,
                'volume_m3': 20, 'measured_at': fields.Datetime.now(), 'reference': 'SYNTH-VOL-20'}
        with self.assertRaises(ValidationError):
            evidence.create(dict(vals, state='verified'))
        rec = evidence.create(vals)
        self.assertIsNone(trip._mg_volume_evidence())
        with self.assertRaises(AccessError):
            rec.action_verify()
        with self.assertRaises(AccessError):
            rec.write({'volume_m3': 1})
        rec.with_user(reviewer).action_verify()
        self.assertEqual(trip._mg_volume_evidence(), 20)
        trip.vehicle_id.sudo().mg_max_volume_m3 = 19
        action = trip.action_mg_open_fleet_precheck()
        report = trip.env[action['res_model']].browse(action['res_id'])
        self.assertTrue(report.volume_verified)
        self.assertEqual(report.volume_m3, 20)
        self.assertIn('volume exceeds', report.findings)
        trip.vehicle_id.sudo().mg_max_volume_m3 = 20
        self.assertNotIn('volume exceeds', report.browse(trip.action_mg_open_fleet_precheck()['res_id']).findings)
        with self.assertRaises(ValidationError):
            trip.action_assign()
        rec.with_user(reviewer).action_withdraw('Synthetic measurement superseded')
        self.assertIsNone(trip._mg_volume_evidence())
        self.assertNotEqual(evidence.create(vals), rec)
        self.assertEqual(trip.state, 'draft')
