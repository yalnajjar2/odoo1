from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_internal_receipt_match.tests import test_receipt


@tagged('post_install', '-at_install')
class TestInternalReceiptException(test_receipt.TestInternalReceiptMatch):

    def _exception_fixture(self):
        trip, order, reviewer = self._match_fixture()
        group = self.env.ref('mg_internal_receipt_exception.group_receipt_exception_reviewer')
        reviewer.sudo().group_ids = [Command.link(group.id)]
        order.env.user.sudo().group_ids = [Command.link(group.id)]
        self._accept_stock(order.mg_internal_receiving_id, 12)
        match = self._record_match(order)
        match.with_user(reviewer).action_confirm_match()
        return trip, order, reviewer, match

    def _observed(self, match, kind, quantity):
        order = match.order_id
        line = (order.mg_internal_loading_id.move_line_ids if kind == 'unmatched'
                else order.mg_internal_receiving_id.move_line_ids)
        return dict(match_id=match.id, kind=kind, native_line_id=line.id, quantity=quantity,
                    observed_at=fields.Datetime.now(), reference='SYN-INCIDENT-01', reason='Synthetic observed evidence')

    def test_native_exception_limit_dual_review_and_damage_not_counted_twice(self):
        trip, order, reviewer, partial = self._exception_fixture()
        model = order.env['mg.internal.receipt.exception']
        with self.assertRaisesRegex(ValidationError, 'cancelled backorder'), self.cr.savepoint():
            model.create(self._observed(partial, 'unmatched', 23))
        damage = model.create(self._observed(partial, 'damage', 2))
        order.mg_internal_receiving_id.backorder_ids.sudo().action_cancel()
        with self.assertRaisesRegex(ValidationError, 'latest independently'), self.cr.savepoint():
            damage.with_user(reviewer).action_review()
        damage.with_user(reviewer).action_supersede()
        match = self._record_match(order)
        match.with_user(reviewer).action_confirm_match()
        before = {m: self.env[m].search_count([]) for m in ('stock.picking', 'stock.move', 'account.move', 'mg.transport.pod')}
        with self.assertRaisesRegex(ValidationError, 'cannot exceed'), self.cr.savepoint():
            model.create(self._observed(match, 'unmatched', 24))
        with self.assertRaisesRegex(ValidationError, 'cannot exceed'), self.cr.savepoint():
            model.create(self._observed(match, 'damage', 13))
        unmatched = model.create(self._observed(match, 'unmatched', 23))
        damaged = model.create(self._observed(match, 'damage', 2))
        with self.assertRaisesRegex(ValidationError, 'current exception already'), self.cr.savepoint():
            model.create(self._observed(match, 'unmatched', 1))
        with self.assertRaises(AccessError), self.cr.savepoint():
            unmatched.action_review()
        unmatched.with_user(reviewer).action_review()
        damaged.with_user(reviewer).action_review()
        self.assertEqual(unmatched.state, 'reviewed')
        self.assertEqual(damaged.state, 'reviewed')
        self.assertEqual(match.snapshot['totals'][0][2:], [35, 12, 23])
        self.assertEqual(damage.state, 'superseded')
        self.assertFalse(trip.actual_start or trip.pod_ids or order.invoice_id)
        self.assertEqual({m: self.env[m].search_count([]) for m in before}, before)
        with self.assertRaises(AccessError), self.cr.savepoint():
            unmatched.write({'quantity': 0})
