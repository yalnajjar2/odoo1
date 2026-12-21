from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.mg_internal_trip_assignment.tests import test_assignment


@tagged('post_install', '-at_install')
class TestInternalAssignmentRelease(test_assignment.TestReviewedInternalTripAssignment):

    def test_release_preserves_custody_and_requires_new_review(self):
        env = self.env
        trip, original = self._make_reviewed_assignment()
        legacy = self._make_legacy_resource_contender(trip)
        company = trip.company_id.sudo()
        company.mg_internal_assignment_enabled = True
        trip.action_mg_assign_reviewed_internal()
        assigned = trip.mg_internal_assigned_at
        action = trip.action_mg_open_assignment_release()
        Wizard = trip.env[action['res_model']]
        wizard = Wizard.browse(action['res_id'])
        counts = {m: env[m].search_count([]) for m in ('stock.picking', 'stock.move', 'account.move')}
        domain = [('product_id', '=', trip.load_ids.mg_loading_product_id.id)]
        balances = lambda: [(q.id, q.quantity, q.reserved_quantity) for q in env['stock.quant'].search(domain)]
        before = balances()
        with self.assertRaisesRegex(ValidationError, 'release reason'), self.cr.savepoint():
            wizard.reason = '   '
            wizard.action_release()
        wizard.reason = 'Synthetic unused truck replaced before departure'
        company.mg_internal_assignment_enabled = False
        # Disabling new assignments cannot strand an existing reservation.
        wizard.action_release()
        event = trip.env['mg.internal.assignment.release'].search([('trip_id', '=', trip.id)])
        self.assertEqual(event.review_id, original)
        self.assertEqual((event.assigned_at, event.assigned_by, event.released_by),
                         (assigned, trip.env.user, trip.env.user))
        self.assertEqual((trip.state, original.state, original.slot), ('draft', 'retired', -original.id))
        self.assertFalse(trip.mg_internal_assignment_review_id or trip.actual_start or trip.actual_end)
        self.assertEqual(event.loading_id.state, 'done')
        self.assertNotEqual(event.receiving_id.state, 'done')
        for op in (lambda: event.write({'reason': 'bogus'}), event.unlink, lambda: event.create({})):
            with self.assertRaises(AccessError), self.cr.savepoint():
                op()
        with self.cr.savepoint():
            legacy._reserve_resources()  # Shared vehicle is now available to legacy planning.
        company.mg_internal_assignment_enabled = True
        with self.assertRaisesRegex(ValidationError, 'completed independent review'), self.cr.savepoint():
            trip.action_mg_assign_reviewed_internal()
        action = trip.action_mg_open_internal_review()
        fresh = trip.env[action['res_model']].browse(action['res_id'])
        self.assertNotEqual(original.id, fresh.id)
        fresh.with_user(original.reviewed_by).action_review()
        trip.action_mg_assign_reviewed_internal()
        revisions = (trip.vehicle_id.mg_dispatch_revision, trip.driver_id.dispatch_revision)
        wizard.action_release()  # Stale repeat cannot touch fresh evidence or its reservation.
        self.assertEqual(trip.mg_internal_assignment_review_id, fresh)
        self.assertEqual(trip.state, 'assigned')
        self.assertEqual((trip.vehicle_id.mg_dispatch_revision, trip.driver_id.dispatch_revision), revisions)
        self.assertEqual(trip.env[event._name].search_count([('trip_id', '=', trip.id)]), 1)
        self.assertEqual(balances(), before)
        self.assertEqual({m: env[m].search_count([]) for m in counts}, counts)

    def test_release_refuses_other_company_and_departed_trip(self):
        trip, review = self._make_reviewed_assignment()
        trip.company_id.sudo().mg_internal_assignment_enabled = True
        trip.action_mg_assign_reviewed_internal()
        other = self.env['res.company'].create({'name': 'Synthetic foreign release company'})
        outsider = new_test_user(self.env, login='unrelated_internal_releaser',
            groups='mg_land_transport.group_transport_manager,stock.group_stock_user,fleet.fleet_group_user',
            company_id=other.id, company_ids=[Command.set(other.ids)])
        foreign = trip.with_user(outsider).with_context(allowed_company_ids=other.ids)
        with self.assertRaises(AccessError), self.cr.savepoint():
            foreign.action_mg_open_assignment_release()
        action = trip.action_mg_open_assignment_release()
        wizard = trip.env[action['res_model']].browse(action['res_id'])
        wizard.reason = 'Must not release after departure evidence'
        # Synthetic historical state only; no departure action is enabled by this module.
        trip._mg_apply_trip_transition('assigned', {'actual_start': fields.Datetime.now()})
        with self.assertRaisesRegex(ValidationError, 'unused internal assignment'), self.cr.savepoint():
            wizard.action_release()
        self.assertEqual(trip.mg_internal_assignment_review_id, review)

    def test_resource_profile_safeguards_do_not_depend_on_trip_visibility(self):
        trip, _review = self._make_reviewed_assignment()
        legacy = self._make_legacy_resource_contender(trip)
        editor = legacy.env.user
        asset = trip.vehicle_id.with_user(editor)
        driver = trip.driver_id.with_user(editor)
        asset.check_access('write')
        driver.check_access('write')
        trip.company_id.sudo().mg_internal_assignment_enabled = True
        trip.action_mg_assign_reviewed_internal()
        self.assertFalse(legacy.search([('id', '=', trip.id)]))
        from odoo.exceptions import UserError

        with self.assertRaisesRegex(UserError, 'Release active dispatches'), self.cr.savepoint():
            asset.write({'mg_max_volume_m3': 21})
        with self.assertRaisesRegex(UserError, 'Release active dispatches'), self.cr.savepoint():
            driver.write({'license_expiry': fields.Date.today()})
        # A safety alert must still be recorded without editing certified specs.
        asset.write({'mg_readiness': 'blocked'})
        driver.write({'available': False})
        self.assertEqual(asset.mg_readiness, 'blocked')
        self.assertFalse(driver.available)
        action = trip.action_mg_open_assignment_release()
        wizard = trip.env[action['res_model']].browse(action['res_id'])
        wizard.reason = 'Synthetic unsafe vehicle stood down'
        wizard.action_release()
        asset.write({'mg_max_volume_m3': 21})
        driver.write({'license_expiry': fields.Date.today()})
        self.assertEqual(asset.mg_max_volume_m3, 21)
        self.assertEqual(driver.license_expiry, fields.Date.today())
        self.assertEqual(trip.state, 'draft')
        self.assertFalse(trip.actual_start)
