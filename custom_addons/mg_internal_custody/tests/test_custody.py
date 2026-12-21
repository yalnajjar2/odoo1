from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_internal_trip_assignment.tests import test_assignment


@tagged('post_install', '-at_install')
class TestInternalCustody(test_assignment.TestReviewedInternalTripAssignment):

    def _fixture(self):
        trip, review = self._make_reviewed_assignment()
        group = self.env.ref('mg_internal_custody.group_custody_reviewer')
        review.reviewed_by.sudo().group_ids = [Command.link(group.id)]
        trip.env.user.sudo().group_ids = [Command.link(group.id)]
        trip.company_id.sudo().mg_internal_assignment_enabled = True
        trip.action_mg_assign_reviewed_internal()
        return trip, review

    def _observation(self, trip):
        return {'trip_id': trip.id, 'reference': 'SYN-CUSTODY-01',
                'observed_at': fields.Datetime.now(), 'observed_kg': 35000,
                'observed_package_ids': [Command.set(trip.load_ids.mg_loading_move_line_id.result_package_id.ids)]}

    def test_observation_separation_safety_hold_and_release_replay(self):
        trip, review = self._fixture()
        custody = trip.env['mg.internal.loading.custody']
        obs = self._observation(trip)
        counts = {m: self.env[m].search_count([]) for m in ('stock.picking', 'stock.move', 'account.move')}
        for wrong in (dict(obs, observed_kg=34900), dict(obs, observed_package_ids=[Command.clear()])):
            with self.assertRaisesRegex(ValidationError, 'must match'), self.cr.savepoint():
                custody.create(wrong)
        evidence = custody.create(obs)
        with self.assertRaises(AccessError), self.cr.savepoint():
            evidence.action_verify()
        verifier = evidence.with_user(review.reviewed_by)
        with self.assertRaisesRegex(ValidationError, 'not marked ready'), self.cr.savepoint():
            trip.vehicle_id.sudo().mg_readiness = 'blocked'
            verifier.action_verify()
        with self.assertRaisesRegex(ValidationError, 'unavailable'), self.cr.savepoint():
            trip.driver_id.sudo().available = False
            verifier.action_verify()
        with self.assertRaisesRegex(ValidationError, 'permit'), self.cr.savepoint():
            trip.vehicle_id.sudo().mg_permit_expiry = False
            verifier.action_verify()
        self.assertTrue(verifier.action_verify())
        self.assertEqual(evidence.state, 'verified')
        self.assertEqual(evidence.checked_by, review.reviewed_by)
        with self.assertRaises(AccessError), self.cr.savepoint():
            evidence.write({'reference': 'not the original'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trip.action_start()
        self.assertFalse(trip.actual_start)
        action = trip.action_mg_open_assignment_release()
        wizard = trip.env[action['res_model']].browse(action['res_id'])
        wizard.reason = 'Synthetic assignment released'
        wizard.action_release()
        action = trip.action_mg_open_internal_review()
        fresh = trip.env[action['res_model']].browse(action['res_id'])
        fresh.with_user(review.reviewed_by).action_review()
        trip.action_mg_assign_reviewed_internal()
        with self.assertRaisesRegex(ValidationError, 'different or released assignment'), self.cr.savepoint():
            verifier.action_verify()
        self.assertEqual(evidence.state, 'verified')  # Historical decision preserved.
        self.assertEqual(trip.state, 'assigned')
        self.assertEqual({m: self.env[m].search_count([]) for m in counts}, counts)

    def test_native_destination_receipt_is_independent_and_invalidates_custody(self):
        trip, review = self._fixture()
        evidence = trip.env['mg.internal.loading.custody'].create(self._observation(trip))
        receiving = trip.mg_internal_trip_order_id.mg_internal_receiving_id.sudo()
        receiving.action_assign()
        receiving.move_ids.quantity = 35
        receiving.move_ids.picked = True
        receiving.with_context(skip_backorder=True).button_validate()
        self.assertEqual(receiving.state, 'done')
        with self.assertRaisesRegex(ValidationError, 'destination receipt'), self.cr.savepoint():
            evidence.with_user(review.reviewed_by).action_verify()
        self.assertEqual(evidence.state, 'recorded')
        self.assertFalse(trip.actual_start)
