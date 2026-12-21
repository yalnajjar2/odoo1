from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.mg_internal_dispatch_plan.tests import test_plan


@tagged('post_install', '-at_install')
class TestReviewedInternalTripAssignment(test_plan.TestInternalDispatchPlan):

    def _make_reviewed_assignment(self):
        trip, _destination = self._make_internal_draft(packaged=True)
        env = self.env
        reviewer = new_test_user(env, login='internal_assignment_independent',
            groups='mg_internal_dispatch_review.group_dispatch_reviewer,mg_land_transport.group_transport_manager,'
                   'stock.group_stock_manager,fleet.fleet_group_user,mg_address_fleet_precheck.group_package_volume')
        trip.env.user.sudo().group_ids = [Command.link(env.ref('mg_address_fleet_precheck.group_package_volume').id)]
        expiry = fields.Date.today() + timedelta(days=30)
        category = env['mg.driver.license.category'].create({
            'company_id': trip.company_id.id, 'name': 'Synthetic assignment permit class', 'code': 'SYN-ASG'})
        trip.company_id.sudo().mg_address_license_category_id = category
        trip.vehicle_id.sudo().write({'mg_readiness': 'ready', 'mg_max_weight_kg': 35000,
            'mg_max_volume_m3': 20, 'mg_permit_expiry': expiry})
        trip.driver_id.sudo().write({'available': True, 'license_expiry': expiry,
            'license_category_ids': [Command.set(category.ids)]})
        trip.action_mg_import_internal_loads()
        source = trip.mg_plan_picking_ids
        measurement = trip.env['mg.address.package.volume'].create({
            'trip_id': trip.id, 'picking_id': source.id, 'package_id': source.move_line_ids.package_id.id,
            'measured_at': fields.Datetime.now(), 'volume_m3': 20, 'reference': 'SYN-ASSIGN-20'})
        measurement.with_user(reviewer).action_verify()
        action = trip.action_mg_open_internal_review()
        review = trip.env[action['res_model']].browse(action['res_id'])
        review.with_user(reviewer).action_review()
        return trip, review

    def _make_legacy_resource_contender(self, trip):
        env = self.env
        origin, dest = env['mg.location'].create([
            {'name': code, 'code': code, 'kind': 'warehouse', 'country_id': env.ref('base.ye').id}
            for code in ('ASG-LEG-O', 'ASG-LEG-D')])
        route = env['mg.transport.route'].create({'name': 'Independent legacy reservation', 'company_id': trip.company_id.id,
            'origin_id': origin.id, 'destination_id': dest.id, 'distance_km': 5})
        actor = new_test_user(env, login='legacy_transport_no_inventory',
            groups='mg_land_transport.group_transport_manager,fleet.fleet_group_user')
        return env['mg.transport.trip'].with_user(actor).create({'route_id': route.id, 'company_id': trip.company_id.id,
            'vehicle_id': trip.vehicle_id.id, 'driver_id': trip.driver_id.id,
            'planned_start': trip.planned_start, 'planned_end': trip.planned_end})

    def test_internal_assignment_requires_opt_in_live_review_and_preserves_stock(self):
        trip, review = self._make_reviewed_assignment()
        env = self.env
        legacy = self._make_legacy_resource_contender(trip)
        from odoo.exceptions import UserError

        stock = trip.mg_internal_trip_order_id.mg_internal_loading_id
        incoming = trip.mg_internal_trip_order_id.mg_internal_receiving_id
        counts = {model: env[model].search_count([]) for model in ('stock.move', 'stock.picking', 'account.move')}
        quant_domain = [('product_id', '=', trip.load_ids.mg_loading_product_id.id)]
        quants = env['stock.quant'].search(quant_domain)
        previous = [(q.id, q.quantity, q.reserved_quantity) for q in quants]
        with self.assertRaisesRegex(ValidationError, 'disabled'), self.cr.savepoint():
            trip.action_mg_assign_reviewed_internal()
        with self.assertRaises(AccessError):
            trip.write({'mg_internal_assignment_review_id': review.id})
        other = env['res.company'].create({'name': 'Synthetic Foreign Assigner Company'})
        outsider = new_test_user(env, login='unrelated_internal_assigner',
            groups='mg_land_transport.group_transport_manager,stock.group_stock_user,fleet.fleet_group_user',
            company_id=other.id, company_ids=[Command.set(other.ids)])
        with self.assertRaises(AccessError):
            trip.with_user(outsider).with_context(allowed_company_ids=other.ids).action_mg_assign_reviewed_internal()
        trip.company_id.sudo().mg_internal_assignment_enabled = True
        with self.assertRaisesRegex(ValidationError, 'evidence changed'), self.cr.savepoint():
            trip.vehicle_id.sudo().mg_max_volume_m3 = 21
            trip.action_mg_assign_reviewed_internal()
        self.assertFalse(trip.mg_internal_assignment_review_id)
        self.assertEqual(trip.state, 'draft')
        self.assertTrue(trip.action_mg_assign_reviewed_internal())
        self.assertEqual(trip.state, 'assigned')
        self.assertEqual(trip.mg_internal_assignment_review_id, review)
        self.assertEqual(trip.mg_internal_assigned_by, trip.env.user)
        self.assertTrue(trip.mg_internal_assigned_at)
        revisions = (trip.vehicle_id.mg_dispatch_revision, trip.driver_id.dispatch_revision)
        self.assertTrue(trip.action_mg_assign_reviewed_internal())
        self.assertEqual((trip.vehicle_id.mg_dispatch_revision, trip.driver_id.dispatch_revision), revisions)
        self.assertFalse(legacy.search([('id', '=', trip.id)]))
        with self.assertRaisesRegex(UserError, 'already assigned'), self.cr.savepoint():
            legacy.action_assign()
        self.assertEqual(legacy.state, 'draft')
        for action in (trip.action_start, trip.action_delivered, trip.action_close):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                action()
        self.assertFalse(trip.actual_start or trip.actual_end or trip.settlement_move_id)
        self.assertEqual(stock.state, 'done')
        self.assertNotEqual(incoming.state, 'done')
        self.assertEqual({m: env[m].search_count([]) for m in counts}, counts)
        self.assertEqual([(q.id, q.quantity, q.reserved_quantity) for q in env['stock.quant'].search(quant_domain)],
                         previous)
