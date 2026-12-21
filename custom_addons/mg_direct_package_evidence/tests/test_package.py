from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_direct_port_preflight.tests import test_preflight


@tagged('post_install', '-at_install')
class TestDirectPackageEvidence(test_preflight.TestDirectPortPreflight):

    def _packing_fixture(self, warehouse_package_ref='SYN-WH-60'):
        proposal, vals, reviewer, transport, incoming, policy, docs = self._fixture(
            warehouse_package_ref=warehouse_package_ref)
        incoming.backorder_ids.action_cancel()
        policy.review_enabled = True
        group = self.env.ref('mg_direct_package_evidence.group_packing_reviewer')
        reviewer.sudo().group_ids = [Command.link(group.id)]
        proposal.env.user.sudo().group_ids = [Command.link(group.id)]
        request = proposal.create(dict(vals, cargo_kind='packaged', packing_id=docs['packing'].id,
                                        package_reference='SYN-QUAY-01; SYN-QUAY-02'))
        return request, reviewer, transport, incoming, vals

    def _bundle(self, request, token, qty, gross):
        return dict(request_id=request.id, package_ref=token, packing_row_ref='SYN-PACKING-ROW',
                    handling_ref='SYN-QUAY-MEASURE', lot_ref='SYN-LOT', observed_at=fields.Datetime.now(),
                    quantity=qty, net_kg=qty * 1000, gross_kg=gross)

    def test_packing_evidence_no_overlap_dual_review_and_no_operational_release(self):
        request, reviewer, _transport, incoming, vals = self._packing_fixture()
        model = request.env['mg.direct.package.evidence']
        env = self.env
        counts = {m: env[m].search_count([]) for m in ('stock.package', 'stock.move', 'stock.picking', 'account.move')}
        with self.assertRaisesRegex(ValidationError, 'original warehouse receipt'), self.cr.savepoint():
            model.create(self._bundle(request, '  syn-wh-60 ', 15, 15100))
        with self.assertRaisesRegex(ValidationError, 'gross weight'), self.cr.savepoint():
            model.create(self._bundle(request, 'SYN-QUAY-03', 15, 14999))
        first = model.create(self._bundle(request, 'SYN-QUAY-01', 18, 18125))
        second = model.create(self._bundle(request, 'SYN-QUAY-02', 12, 12180))
        with self.assertRaisesRegex(ValidationError, 'exceed'), self.cr.savepoint():
            model.create(self._bundle(request, 'SYN-QUAY-03', 1, 1010))
        other = request.env[request._name].create(dict(vals, reference='SYN-OTHER', cargo_kind='packaged',
            packing_id=request.packing_id.id, package_reference='SYN-QUAY-01'))
        with self.assertRaisesRegex(ValidationError, 'active evidence'), self.cr.savepoint():
            model.create(self._bundle(other, 'syn-quay-01', 18, 18125))
        with self.assertRaisesRegex(ValidationError, 'exceed'), self.cr.savepoint():
            model.create(self._bundle(other, 'SYN-QUAY-09', 9, 9100))
        bulk = request.env[request._name].create(dict(vals, reference='SYN-BULK-OVERLAP', quantity=9))
        with self.assertRaisesRegex(ValidationError, 'exceeds discharged'), self.cr.savepoint():
            bulk.with_user(reviewer).action_stock_review()
        with self.assertRaises(AccessError), self.cr.savepoint():
            first.action_verify()
        first.with_user(reviewer).action_verify()
        second.with_user(reviewer).action_verify()
        self.assertEqual(first.state, 'verified')
        self.assertEqual(first.net_kg + second.net_kg, 30000)
        self.assertEqual(first.gross_kg + second.gross_kg, 30305)
        self.assertEqual(first.warehouse_snapshot['basis']['warehouse_quantity'], 60)
        with self.assertRaisesRegex(ValidationError, 'separate native evidence'), self.cr.savepoint():
            request.with_user(reviewer).action_stock_review()
        with self.assertRaises(AccessError), self.cr.savepoint():
            first.write({'quantity': 1})
        self.assertEqual({m: env[m].search_count([]) for m in counts}, counts)
        self.assertEqual(incoming.move_ids.quantity, 60)
        self.assertEqual(request.state, 'recorded')

    def test_unidentified_warehouse_receipt_fails_package_comparison(self):
        request, _reviewer, _transport, _incoming, _values = self._packing_fixture(warehouse_package_ref=None)
        with self.assertRaisesRegex(ValidationError, 'unambiguous original package'), self.cr.savepoint():
            request.env['mg.direct.package.evidence'].create(self._bundle(request, 'SYN-QUAY-01', 18, 18125))
