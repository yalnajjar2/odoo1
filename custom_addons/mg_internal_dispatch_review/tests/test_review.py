from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.mg_internal_dispatch_plan.tests import test_plan


@tagged('post_install', '-at_install')
class TestIndependentInternalDispatchReview(test_plan.TestInternalDispatchPlan):

    def test_review_validity_and_separation_without_assignment(self):
        trip, _destination = self._make_internal_draft(packaged=True)
        e = self.env
        grants = ('mg_land_transport.group_transport_manager,stock.group_stock_manager,fleet.fleet_group_user,'
                  'mg_internal_dispatch_review.group_dispatch_reviewer,mg_address_fleet_precheck.group_package_volume')
        reviewer = new_test_user(e, login='independent_internal_trip_reviewer', groups=grants)
        trip.env.user.sudo().group_ids = [Command.link(e.ref(ref).id) for ref in (
            'mg_internal_dispatch_review.group_dispatch_reviewer', 'mg_address_fleet_precheck.group_package_volume')]
        end = fields.Date.today() + timedelta(days=30)
        cat = e['mg.driver.license.category'].create({
            'company_id': trip.company_id.id, 'name': 'Review fixture category', 'code': 'SYN-REV'})
        trip.company_id.sudo().mg_address_license_category_id = cat
        trip.vehicle_id.sudo().write({'mg_readiness': 'ready', 'mg_max_weight_kg': 35000,
            'mg_max_volume_m3': 20, 'mg_permit_expiry': end})
        trip.driver_id.sudo().write({'available': True, 'license_expiry': end,
            'license_category_ids': [Command.set(cat.ids)]})
        trip.action_mg_import_internal_loads()
        with self.assertRaisesRegex(ValidationError, 'full cargo volume'), self.cr.savepoint():
            trip.action_mg_open_internal_review()

        source = trip.mg_plan_picking_ids
        measurement = trip.env['mg.address.package.volume'].create({
            'trip_id': trip.id, 'picking_id': source.id, 'package_id': source.move_line_ids.package_id.id,
            'measured_at': fields.Datetime.now(), 'volume_m3': 20, 'reference': 'SYN-REVIEW-20'})
        measurement.with_user(reviewer).action_verify()
        request = trip.action_mg_open_internal_review()
        review = trip.env[request['res_model']].browse(request['res_id'])
        self.assertEqual(trip.action_mg_open_internal_review()['res_id'], review.id)
        self.assertEqual(review.state, 'pending')
        self.assertEqual(review.snapshot['volume_records'], [measurement.id])
        self.assertEqual(review.snapshot['volume_m3'], 20)
        self.assertIn('35000', review.evidence_summary)
        e['res.lang']._activate_lang('ar_001')
        e['ir.module.module'].search([('name', '=', 'mg_internal_dispatch_review')])._update_translations(
            filter_lang='ar_001')
        ar_summary = review.with_context(lang='ar_001').evidence_summary
        self.assertIn('الحمولة', ar_summary)
        self.assertIn('المركبة رقم', ar_summary)
        with self.assertRaises(AccessError):
            review.action_review()
        with self.assertRaises(AccessError):
            review.with_user(reviewer).write({'state': 'reviewed'})
        with self.assertRaises(AccessError):
            review.with_user(reviewer).create({'trip_id': trip.id, 'state': 'reviewed'})

        trip.vehicle_id.sudo().mg_max_volume_m3 = 21
        with self.assertRaisesRegex(ValidationError, 'Readiness evidence changed'), self.cr.savepoint():
            review.with_user(reviewer).action_review()
        trip.vehicle_id.sudo().mg_max_volume_m3 = 20

        origin, dest = e['mg.location'].create([
            {'name': code, 'code': code, 'kind': 'warehouse', 'country_id': e.ref('base.ye').id}
            for code in ('SYN-REVIEW-O', 'SYN-REVIEW-D')])
        route = e['mg.transport.route'].create({'company_id': trip.company_id.id, 'name': 'Existing review test route',
            'origin_id': origin.id, 'destination_id': dest.id, 'distance_km': 10})
        with self.assertRaisesRegex(ValidationError, 'another trip'), self.cr.savepoint():
            legacy = trip.env['mg.transport.trip'].create({'route_id': route.id, 'company_id': trip.company_id.id,
                'vehicle_id': trip.vehicle_id.id, 'driver_id': trip.driver_id.id,
                'planned_start': trip.planned_start, 'planned_end': trip.planned_end})
            legacy._change_state('assigned', ['draft'])
            review.with_user(reviewer).action_review()

        review.with_user(reviewer).action_review()
        self.assertEqual(review.state, 'reviewed')
        self.assertEqual(review.reviewed_by, reviewer)
        review._mg_require_current_review()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trip.action_assign()
        self.assertEqual(trip.state, 'draft')
        self.assertFalse(trip.actual_start)
        with self.assertRaisesRegex(ValidationError, 'no longer current'), self.cr.savepoint():
            receiving = trip.mg_internal_trip_order_id.mg_internal_receiving_id.sudo()
            receiving.action_assign()
            receiving.move_ids.quantity = 35
            receiving.move_ids.picked = True
            receiving.with_context(skip_backorder=True).button_validate()
            self.assertEqual(receiving.state, 'done')
            review._mg_require_current_review()
        trip.driver_id.sudo().license_expiry = fields.Date.today() - timedelta(days=1)
        with self.assertRaisesRegex(ValidationError, 'license expires'), self.cr.savepoint():
            review._mg_require_current_review()
        trip.driver_id.sudo().license_expiry = end
        measurement.with_user(reviewer).action_withdraw('Synthetic correction')
        with self.assertRaisesRegex(ValidationError, 'full cargo volume'), self.cr.savepoint():
            review._mg_require_current_review()
        review.with_user(reviewer).action_retire()
        self.assertEqual(review.state, 'retired')
        self.assertEqual(review.reviewed_by, reviewer)
