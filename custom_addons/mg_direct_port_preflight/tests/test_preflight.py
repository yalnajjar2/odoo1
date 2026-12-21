from base64 import b64encode
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestDirectPortPreflight(TransactionCase):

    def _fixture(self, warehouse_package_ref=None):
        e = self.env
        add = 'mg_logistics_core.group_logistics_manager,stock.group_stock_user,purchase.group_purchase_user'
        author = new_test_user(e, login='synthetic_direct_author', groups=add + ',purchase.group_purchase_manager')
        stock = new_test_user(e, login='synthetic_direct_stock', groups=add + ',mg_direct_port_preflight.group_direct_stock_reviewer,mg_direct_port_preflight.group_direct_transport_reviewer')
        transport = new_test_user(e, login='synthetic_direct_transport', groups=add + ',mg_direct_port_preflight.group_direct_transport_reviewer,mg_land_transport.group_transport_manager')
        origin, port = e['mg.location'].create([
            {'name': code, 'code': code, 'kind': 'port', 'country_id': e.ref('base.ye').id}
            for code in ('SY-EXPORT', 'SY-PORT')])
        warehouse, destination = e['stock.warehouse'].create([
            {'name': name, 'code': code, 'company_id': e.company.id}
            for name, code in (('Synthetic Import Port', 'SYIMP'), ('Synthetic Inland Depot', 'SYDEP'))])
        partner = e['res.partner'].create({'name': 'Synthetic Carrier Supplier'})
        ton = e.ref('uom.product_uom_ton')
        product = e['product.product'].create({'name': 'Synthetic Bulk Cargo', 'is_storable': True, 'uom_id': ton.id})
        ship = e['mg.shipment'].with_user(author).create({'partner_id': partner.id,
            'origin_id': origin.id, 'destination_id': port.id, 'mg_port_warehouse_id': warehouse.id,
            'leg_ids': [Command.create({'name': 'Synthetic sea leg', 'mode': 'sea',
                        'origin_id': origin.id, 'destination_id': port.id})],
            'line_ids': [Command.create({'name': 'Bulk cargo', 'product_id': product.id, 'uom_id': ton.id, 'quantity': 100})]})
        purchase = e['purchase.order'].create({'partner_id': partner.id, 'picking_type_id': warehouse.in_type_id.id,
            'order_line': [Command.create({'product_id': product.id, 'product_qty': 98,
                                         'product_uom_id': ton.id, 'price_unit': 10})]})
        purchase.button_confirm()
        e['mg.port.goods.allocation'].with_user(author).create({'shipment_line_id': ship.line_ids.id,
                                           'purchase_line_id': purchase.order_line.id, 'quantity': 98})
        kinds = ('bl', 'customs', 'delivery', 'packing')
        docs = {}
        for k in kinds:
            a = e['ir.attachment'].create({'name': k, 'datas': b64encode(k.encode()),
                                           'res_model': 'mg.shipment', 'res_id': ship.id})
            docs[k] = e['mg.shipment.document'].with_user(author).create({
                'shipment_id': ship.id, 'name': k, 'document_type': k, 'attachment_id': a.id})
        now = fields.Datetime.now()
        leg = ship.leg_ids
        voyage = e['mg.external.sea.revision'].with_user(author).create({
            'shipment_id': ship.id, 'leg_id': leg.id, 'booking_ref': 'SYN-BKG', 'booking_provider_id': partner.id,
            'shipping_line_id': partner.id, 'vessel_name': 'Synthetic external ship', 'voyage_ref': 'SYN-VOY',
            'event_kind': 'shipped', 'waybill_id': docs['bl'].id, 'departed_at': now - timedelta(days=1)})
        voyage.with_user(stock).action_file()
        arrival = e['mg.port.arrival'].with_user(author).create({
            'leg_id': leg.id, 'arrived_at': now - timedelta(hours=3), 'reference': 'SYN-PORT-ARR'})
        tally = e['mg.port.discharge.tally'].with_user(author).create({
            'arrival_id': arrival.id, 'cargo_id': ship.line_ids.id, 'bill_id': docs['bl'].id, 'declared_qty': 100,
            'discharged_qty': 98, 'observed_at': now - timedelta(hours=1), 'stage': 'final', 'evidence_ref': 'SYN-TALLY'})
        release = e['mg.port.documentary.release'].with_user(author).create({
            'leg_id': leg.id, 'authority': 'Synthetic issuer', 'external_reference': 'SYN-REL',
            'issued_at': now - timedelta(hours=1), 'valid_until': now + timedelta(days=1),
            'customs_id': docs['customs'].id, 'delivery_id': docs['delivery'].id, 'transport_id': docs['bl'].id})
        release.with_user(stock).action_verify()
        incoming = purchase.picking_ids
        incoming.action_assign()
        incoming.move_ids.quantity = 60
        if warehouse_package_ref:
            package = e['stock.package'].create({'name': warehouse_package_ref})
            incoming.move_line_ids.result_package_id = package
        incoming.move_ids.picked = True
        incoming.with_context(skip_backorder=True).button_validate()
        self.assertEqual(incoming.state, 'done')
        self.assertTrue(incoming.backorder_ids)
        values = dict(tally_id=tally.id, sea_revision_id=voyage.id, release_id=release.id, carrier_id=partner.id,
            carrier_reference='SYN-PERMIT', quay_reference='SYN-QUAY-1', destination_id=destination.id,
            reference='SYN-DIRECT-30', reason='Synthetic staging exercise',
            cargo_kind='bulk', quantity=30, window_start=now + timedelta(hours=1), window_end=now + timedelta(hours=2))
        model = e['mg.direct.port.review'].with_user(author)
        policy = e['mg.direct.port.review.policy'].create({'port_id': port.id, 'reference': 'SYN-REVIEW-POLICY'})
        return model, values, stock, transport, incoming, policy, docs

    def test_opt_in_preflight_two_roles_warehouse_cap_no_stock_action(self):
        model, values, stock, transport, incoming, policy, docs = self._fixture()
        proposal = model.create(values)
        self.assertFalse(policy.review_enabled)
        with self.assertRaisesRegex(ValidationError, 'disabled'), self.cr.savepoint():
            proposal.with_user(stock).action_stock_review()
        policy.review_enabled = True
        with self.assertRaisesRegex(ValidationError, 'exceeds discharged'), self.cr.savepoint():
            proposal.with_user(stock).action_stock_review()  # 60 received + 38 still committed.
        incoming.backorder_ids.action_cancel()
        env = self.env
        counts = {m: env[m].search_count([]) for m in ('stock.picking', 'stock.move', 'account.move', 'mg.transport.trip')}
        before = env['stock.quant']._get_available_quantity(incoming.move_ids.product_id, incoming.location_dest_id, strict=True)
        self.assertEqual(before, 60)
        with self.assertRaises(AccessError), self.cr.savepoint():
            proposal.with_user(transport).action_stock_review()
        proposal.with_user(stock).action_stock_review()
        self.assertEqual((proposal.warehouse_quantity, proposal.unplanned_quantity), (60, 38))
        too_many = model.create(dict(values, reference='SYN-EXTRA-9', quantity=9))
        with self.assertRaisesRegex(ValidationError, 'exceeds discharged'), self.cr.savepoint():
            too_many.with_user(stock).action_stock_review()
        with self.assertRaisesRegex(ValidationError, 'separate actor'), self.cr.savepoint():
            proposal.with_user(stock).action_transport_review()
        proposal.with_user(transport).action_transport_review()
        self.assertEqual(proposal.state, 'reviewed')
        self.assertEqual(proposal.unplanned_quantity - proposal.quantity, 8)
        with self.assertRaises(AccessError), self.cr.savepoint():
            proposal.write({'state': 'reviewed'})
        with self.assertRaisesRegex(ValidationError, 'original packing list'), self.cr.savepoint():
            model.create(dict(values, reference='SYN-PACK-MISSING', cargo_kind='packaged'))
        packed = model.create(dict(values, reference='SYN-PACK', cargo_kind='packaged',
                                   packing_id=docs['packing'].id, package_reference='SYN-PACK-ID'))
        with self.assertRaisesRegex(ValidationError, 'separate native evidence'), self.cr.savepoint():
            packed.with_user(stock).action_stock_review()
        self.assertEqual(env['stock.quant']._get_available_quantity(
            incoming.move_ids.product_id, incoming.location_dest_id, strict=True), before)
        self.assertEqual({m: env[m].search_count([]) for m in counts}, counts)
