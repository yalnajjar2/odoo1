import logging
from unittest.mock import patch

from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_internal_route_suitability.tests import test_suitability

log = logging.getLogger(__name__)


@tagged('post_install', '-at_install')
class TestInternalTripExecution(test_suitability.TestInternalRouteSuitability):

    def test_controlled_execution_then_original_receipt(self):
        trip, custody, reviewer = self._route_fixture()
        custody.with_user(reviewer).action_verify()
        rec = trip.env['mg.internal.route.suitability'].create(self._suitability_values(custody))
        rec.with_user(reviewer).action_verify()

        with self.assertRaisesRegex(ValidationError, 'operational field'), self.cr.savepoint():
            trip.with_context(is_live=True).action_start()
        self.assertFalse(trip.actual_start)
        with self.assertRaises(AccessError), self.cr.savepoint():
            trip.write({'mg_departure_assessment_id': rec.id})
        with self.assertRaises(AccessError), self.cr.savepoint():
            trip.with_user(self.env.ref('base.public_user')).action_start()

        # Replace only the private provider dependency in the test process.
        # Keep current local suitability, independent custody and all trip controls.
        with patch.object(type(rec), '_mg_require_operational_evidence',
                          type(rec)._mg_current_local_evidence):
            with self.assertRaises(ValidationError), self.cr.savepoint():
                trip.vehicle_id.sudo().mg_readiness = 'blocked'
                trip.action_start()
            self.assertTrue(trip.action_start())
            first_departure = trip.actual_start
            self.assertTrue(trip.action_start())
            self.assertEqual(trip.actual_start, first_departure)
        self.assertEqual(trip.state, 'in_progress')
        self.assertEqual(trip.mg_departure_assessment_id, rec)
        with self.assertRaisesRegex(ValidationError, 'complete original receipt'), self.cr.savepoint():
            trip.action_delivered()

        order = trip.mg_internal_trip_order_id
        picking = order.mg_internal_receiving_id.sudo()
        picking.action_assign()
        picking.move_ids.quantity = 35
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')
        act = order.action_mg_capture_internal_receipt()
        match = trip.env[act['res_model']].browse(act['res_id'])
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trip.action_delivered()
        reviewer.sudo().group_ids = [Command.link(self.env.ref(
            'mg_internal_receipt_match.group_destination_match_reviewer').id)]
        match.with_user(reviewer).action_confirm_match()
        self.assertTrue(trip.action_delivered())
        self.assertEqual(trip.state, 'delivered')
        self.assertEqual(trip.actual_end, picking.date_done)
        self.assertEqual(trip.mg_destination_match_id, match)
        self.assertTrue(trip.action_delivered())
        self.assertFalse(order.invoice_id or trip.settlement_move_id)
        log.info('TEST_EXECUTION_EVIDENCE trip=%s received=35 route_provider=simulated state=%s receipt=%s',
                 trip.name, trip.state, picking.name)
