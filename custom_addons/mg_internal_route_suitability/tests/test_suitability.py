from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_internal_custody.tests import test_custody


@tagged('post_install', '-at_install')
class TestInternalRouteSuitability(test_custody.TestInternalCustody):

    def _route_fixture(self):
        trip, review = self._fixture()
        # The verified assignment protects axles; stand down, configure and obtain
        # a new assignment and review before recording the test dimensions.
        dialog = trip.action_mg_open_assignment_release()
        wizard = trip.env[dialog['res_model']].browse(dialog['res_id'])
        wizard.reason = 'Configure synthetic fixture axles'
        wizard.action_release()
        trip.vehicle_id.sudo().mg_axle_count = 4
        action = trip.action_mg_open_internal_review()
        review = trip.env[action['res_model']].browse(action['res_id'])
        reviewer = self.env['res.users'].search([('login', '=', 'internal_assignment_independent')])
        review.with_user(reviewer).action_review()
        trip.action_mg_assign_reviewed_internal()
        group = self.env.ref('mg_internal_route_suitability.group_local_route_reviewer')
        reviewer.sudo().group_ids = [Command.link(group.id)]
        trip.env.user.sudo().group_ids = [Command.link(group.id)]
        custody = trip.env['mg.internal.loading.custody'].create(self._observation(trip))
        return trip, custody, reviewer

    def _suitability_values(self, custody):
        return {
            'custody_id': custody.id, 'reference': 'SYN-LOCAL-ROUTE-1', 'authority': 'Synthetic assessor',
            'assessor_notes': 'Synthetic restrictions checklist',
            'weighing_reference': 'SYN-GROSS-47500', 'axle_reference': 'SYN-AXLES-4',
            'gross_kg': 47500, 'height_m': 4, 'width_m': 2.5, 'length_m': 11,
            'axle_count': 4, 'warnings': 'none', 'evidence_class': 'synthetic',
            'assessed_at': fields.Datetime.now(), 'valid_until': custody.trip_id.planned_end + timedelta(hours=1),
        }

    def test_route_suitability_requires_custody_and_never_accepts_mock_for_operations(self):
        trip, custody, reviewer = self._route_fixture()
        model = trip.env['mg.internal.route.suitability']
        values = self._suitability_values(custody)
        with self.assertRaisesRegex(ValidationError, 'custody verification'), self.cr.savepoint():
            model.create(values)
        custody.with_user(reviewer).action_verify()
        for wrong, message in (
                ({'gross_kg': 35000}, 'gross weight'), ({'axle_count': 5}, 'matching axles'),
                ({'valid_until': fields.Datetime.now() - timedelta(seconds=1)}, 'current')):
            with self.assertRaisesRegex(ValidationError, message), self.cr.savepoint():
                model.create(dict(values, **wrong))
        self.assertFalse(model.search_count([('custody_id', '=', custody.id)]))
        rec = model.create(dict(values, warnings='unresolved'))
        with self.assertRaises(AccessError), self.cr.savepoint():
            rec.action_verify()
        with self.assertRaisesRegex(ValidationError, 'Resolve and document'), self.cr.savepoint():
            rec.with_user(reviewer).action_verify()
        with self.assertRaisesRegex(ValidationError, 'previous route assessment'), self.cr.savepoint():
            model.create(values)
        rec.with_user(reviewer).action_retire()
        rec = model.create(values)
        self.assertTrue(rec.with_user(reviewer).action_verify())
        self.assertEqual(rec.state, 'verified')
        self.assertEqual(rec.snapshot['custody']['weight_kg'], 35000)
        self.assertEqual(rec.gross_kg, 47500)
        with self.assertRaisesRegex(ValidationError, 'operational field'), self.cr.savepoint():
            rec._mg_require_operational_evidence()
        with self.assertRaises(AccessError), self.cr.savepoint():
            rec.write({'evidence_class': 'field'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            trip.action_start()
        self.assertFalse(trip.actual_start)
        wizard = trip.action_mg_open_assignment_release()
        action = trip.env[wizard['res_model']].browse(wizard['res_id'])
        action.reason = 'Synthetic change of vehicle'
        action.action_release()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            rec.with_user(reviewer).action_verify()
        self.assertEqual(rec.state, 'verified')
        self.assertEqual(trip.state, 'draft')
