from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import new_test_user, tagged
from odoo.addons.mg_internal_dispatch_plan.tests import test_plan


@tagged('post_install', '-at_install')
class TestInternalReceiptMatch(test_plan.TestInternalDispatchPlan):

    def _record_match(self, order):
        action = order.action_mg_capture_internal_receipt()
        return order.env[action['res_model']].browse(action['res_id'])

    def _accept_stock(self, picking, qty, package=None):
        picking = picking.sudo()
        picking.action_assign()
        picking.move_ids.quantity = qty
        if package:
            picking.move_line_ids.write({'package_id': package.id, 'result_package_id': package.id})
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')

    def _match_fixture(self, packaged=False):
        trip, _destination = self._make_internal_draft(packaged=packaged)
        order = trip.mg_internal_trip_order_id
        group = self.env.ref('mg_internal_receipt_match.group_destination_match_reviewer')
        order.env.user.sudo().group_ids = [Command.link(group.id)]
        reviewer = new_test_user(self.env, login='synthetic_destination_match_reviewer',
            groups='mg_land_transport.group_transport_manager,stock.group_stock_user,'
                   'mg_internal_receipt_match.group_destination_match_reviewer')
        return trip, order, reviewer

    def test_partial_backorder_and_full_match_do_not_move_stock_or_record_pod(self):
        trip, order, reviewer = self._match_fixture()
        original = order.mg_internal_receiving_id
        initial = self._record_match(order)
        self.assertEqual(initial.receipt_state, 'pending')
        self.assertEqual(initial.snapshot['totals'][0][2:], [35.0, 0, 35.0])
        self.assertEqual(initial, self._record_match(order))
        with self.assertRaisesRegex(ValidationError, 'completed receipt'), self.cr.savepoint():
            initial.with_user(reviewer).action_confirm_match()
        self._accept_stock(original, 12)
        backorder = original.backorder_ids
        backorder.ensure_one()
        self.assertNotEqual(backorder.state, 'done')
        partial = self._record_match(order)
        self.assertEqual(partial.receipt_state, 'partial')
        self.assertEqual(partial.snapshot['totals'][0][2:], [35.0, 12.0, 23.0])
        self.assertEqual(partial.receipt_chain_ids, original | backorder)
        self.assertEqual(partial, self._record_match(order))
        with self.assertRaises(AccessError), self.cr.savepoint():
            partial.action_confirm_match()
        partial.with_user(reviewer).action_confirm_match()
        self._accept_stock(backorder, 23)
        env = self.env
        counts = {m: env[m].search_count([]) for m in ('stock.picking', 'stock.move', 'account.move', 'mg.transport.pod')}
        full = self._record_match(order)
        self.assertEqual((initial.version, partial.version, full.version), (1, 2, 3))
        self.assertEqual(full.receipt_state, 'matched')
        self.assertEqual(full.snapshot['totals'][0][2:], [35.0, 35.0, 0])
        with self.assertRaisesRegex(ValidationError, 'Capture current'), self.cr.savepoint():
            partial.with_user(reviewer).action_confirm_match()
        full.with_user(reviewer).action_confirm_match()
        self.assertEqual(full.confirmed_by, reviewer)
        self.assertEqual(partial.confirmed_by, reviewer)
        self.assertEqual(full, self._record_match(order))
        with self.assertRaises(AccessError), self.cr.savepoint():
            full.write({'receipt_state': 'pending'})
        source = order.mg_internal_loading_id
        locations = [source.location_id, source.location_dest_id, original.location_dest_id]
        quantities = [sum(env['stock.quant'].search([('product_id', '=', order.line_ids.product_id.id),
                                                     ('location_id', '=', location.id)]).mapped('quantity'))
                      for location in locations]
        self.assertEqual(quantities, [63, 0, 35])
        self.assertEqual({m: env[m].search_count([]) for m in counts}, counts)
        self.assertFalse(trip.actual_start or trip.pod_ids or order.invoice_id)
        self.assertEqual(trip.state, 'draft')

    def test_intact_package_preserved_and_outside_company_denied(self):
        _trip, order, _reviewer = self._match_fixture(packaged=True)
        package = order.line_ids.mg_internal_package_id
        self._accept_stock(order.mg_internal_receiving_id, 35, package)
        match = self._record_match(order)
        self.assertEqual(match.receipt_state, 'matched')
        self.assertEqual(match.snapshot['receipts'][0][2][3], package.id)
        other = self.env['res.company'].create({'name': 'Synthetic outside receipt company'})
        user = new_test_user(self.env, login='outside_receipt_match',
            groups='stock.group_stock_user,mg_land_transport.group_transport_manager',
            company_id=other.id, company_ids=[Command.set(other.ids)])
        foreign = order.with_user(user).with_context(allowed_company_ids=other.ids)
        with self.assertRaises(AccessError), self.cr.savepoint():
            foreign.action_mg_capture_internal_receipt()
