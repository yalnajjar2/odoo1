from base64 import b64encode
from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPortCorridor(TransactionCase):

    def _warehouse(self, code, name, steps='one_step'):
        country = self.env.ref('base.ye')
        partner = self.env['res.partner'].create({'name': name, 'street': f'Synthetic {code} street', 'country_id': country.id})
        return self.env['stock.warehouse'].create({
            'name': name, 'code': code, 'company_id': self.env.company.id,
            'reception_steps': steps, 'partner_id': partner.id,
        })

    def _finish_stock(self, picking, quantity):
        picking.action_assign()
        if picking.move_ids.quantity != quantity:
            picking.move_ids.quantity = quantity
        picking.move_ids.picked = True
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state, 'done')

    def _counts(self):
        return {m: self.env[m].search_count([]) for m in (
            'stock.picking', 'stock.move', 'sale.order', 'account.move', 'mg.transport.trip',
            'mg.transport.pod', 'mg.road.dispatch.plan', 'mg.road.trip.fare',
        )}

    def _finish_packaged(self, picking, package, packaged, loose=0, incoming=False):
        move = picking.move_ids
        move.ensure_one()
        move._do_unreserve()
        lines = self.env['stock.move.line']
        for quantity, parcel in ((packaged, package), (loose, self.env['stock.package'])):
            if quantity:
                lines |= self.env['stock.move.line'].create({
                    'move_id': move.id, 'picking_id': picking.id, 'product_id': move.product_id.id,
                    'product_uom_id': move.product_uom.id, 'quantity': quantity,
                    'location_id': move.location_id.id, 'location_dest_id': move.location_dest_id.id,
                    'package_id': parcel.id if not incoming else False, 'result_package_id': parcel.id,
                })
        lines.picked = True
        self._finish_stock(picking, packaged + loose)

    def _corridor_through_native_loading(self, packaged=False):
        env = self.env
        wh = self._warehouse('C6AP', 'Synthetic Corridor Port', 'two_steps')
        destination = self._warehouse('C6AD', 'Synthetic Corridor Destination')
        managed_input = wh.wh_input_stock_loc_id
        wh.mg_port_control_input = True
        ton = env.ref('uom.product_uom_ton')
        product = env['product.product'].create({'name': 'Synthetic Corridor Bulk', 'is_storable': True, 'uom_id': ton.id})
        vendor = env['res.partner'].create({'name': 'Synthetic Corridor Supplier'})
        origin, port = env['mg.location'].create([
            {'name': code, 'code': code, 'kind': 'port', 'country_id': env.ref('base.ye').id}
            for code in ('C6A-OUT', 'C6A-IN')])
        author = new_test_user(env, login='corridor_author', groups='mg_logistics_core.group_logistics_manager,'
            'stock.group_stock_manager,purchase.group_purchase_manager,mg_land_transport.group_transport_manager')
        reviewer = new_test_user(env, login='corridor_reviewer', groups='mg_logistics_core.group_logistics_manager,'
            'stock.group_stock_user,purchase.group_purchase_user,mg_land_transport.group_transport_manager,'
            'mg_internal_receipt_match.group_destination_match_reviewer')
        ship = env['mg.shipment'].with_user(author).create({
            'partner_id': vendor.id, 'origin_id': origin.id, 'destination_id': port.id,
            'mg_port_warehouse_id': wh.id,
            'leg_ids': [Command.create({'name': 'Corridor sea leg', 'mode': 'sea', 'origin_id': origin.id,
                                        'destination_id': port.id})],
            'line_ids': [Command.create({'name': 'Billed cargo', 'product_id': product.id, 'quantity': 100,
                                         'uom_id': ton.id})],
        })
        po = env['purchase.order'].create({'partner_id': vendor.id, 'picking_type_id': wh.in_type_id.id,
            'order_line': [Command.create({'product_id': product.id, 'product_qty': 98,
                                         'product_uom_id': ton.id, 'price_unit': 10})]})
        po.button_confirm()
        allocation = env['mg.port.goods.allocation'].with_user(author).create({
            'shipment_line_id': ship.line_ids.id, 'purchase_line_id': po.order_line.id, 'quantity': 98})
        receipt = po.picking_ids.filtered(lambda p: p.picking_type_code == 'incoming')
        leg = ship.leg_ids
        docs = {}
        for kind in ('bl', 'delivery', 'customs'):
            attachment = env['ir.attachment'].create({'name': kind, 'datas': b64encode(kind.encode()),
                                                       'res_model': 'mg.shipment', 'res_id': ship.id})
            docs[kind] = env['mg.shipment.document'].with_user(author).create({
                'name': kind, 'document_type': kind, 'shipment_id': ship.id, 'attachment_id': attachment.id})
        now = fields.Datetime.now()
        before_tally = self._counts()
        sea = env['mg.external.sea.revision'].with_user(author).create({
            'shipment_id': ship.id, 'leg_id': leg.id, 'booking_provider_id': vendor.id, 'shipping_line_id': vendor.id,
            'booking_ref': 'SYN-C6A-BOOK', 'event_kind': 'shipped', 'waybill_id': docs['bl'].id,
            'vessel_name': 'Synthetic External Ship', 'voyage_ref': 'C6A-VOY', 'departed_at': now - timedelta(days=1),
        })
        sea.with_user(reviewer).action_file()
        arrive = env['mg.port.arrival'].with_user(author).create({
            'leg_id': leg.id, 'arrived_at': now - timedelta(hours=2), 'reference': 'C6A-ARR'})
        tally = env['mg.port.discharge.tally'].with_user(author).create({
            'arrival_id': arrive.id, 'cargo_id': ship.line_ids.id, 'bill_id': docs['bl'].id,
            'declared_qty': 100, 'discharged_qty': 98, 'stage': 'final', 'observed_at': now - timedelta(hours=1),
            'evidence_ref': 'C6A-TALLY'})
        self.assertEqual((tally.shortage, tally.excess), (2, 0))
        self.assertEqual(self._counts(), before_tally)
        self.assertNotEqual(receipt.state, 'done')
        release = env['mg.port.documentary.release'].with_user(author).create({
            'leg_id': leg.id, 'authority': 'Synthetic Port Release', 'external_reference': 'C6A-REL',
            'issued_at': now - timedelta(hours=1), 'valid_until': now + timedelta(hours=4),
            'customs_id': docs['customs'].id, 'delivery_id': docs['delivery'].id,
            'transport_id': docs['bl'].id,
        })
        with self.assertRaises(AccessError), self.cr.savepoint():
            release.action_verify()

        def balance(loc):
            return sum(env['stock.quant'].search([('product_id', '=', product.id),
                                                 ('location_id', '=', loc.id)]).mapped('quantity'))

        package = env['stock.package'].create({'name': 'SYN-CORRIDOR-35'}) if packaged else False
        if package:
            self._finish_packaged(receipt, package, 35, 63, incoming=True)
        else:
            self._finish_stock(receipt, 98)
        putaway = receipt.move_ids.move_dest_ids.picking_id
        self.assertEqual((balance(managed_input), balance(wh.lot_stock_id)), (98, 0))
        evidence = env['mg.port.receipt.evidence'].with_user(reviewer).create({
            'shipment_line_id': tally.cargo_id.id, 'move_id': receipt.move_ids.id})
        self.assertEqual(evidence.receipt_stage, 'controlled_input')
        self.assertEqual(evidence.receipt_quantity, 98)
        self.assertEqual(evidence.purchase_line_id, po.order_line)
        self.assertEqual(balance(wh.lot_stock_id), 0)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            evidence.create({'shipment_line_id': tally.cargo_id.id, 'move_id': receipt.move_ids.id})
        putaway.move_ids.with_user(author).write({'mg_port_allocation_id': allocation.id, 'mg_port_release_id': release.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._finish_stock(putaway, 98)

        transit = env['stock.location'].create({'name': 'Synthetic Corridor Transit', 'usage': 'transit',
                                                'company_id': env.company.id})
        loading = env['stock.picking'].create({'picking_type_id': wh.int_type_id.id,
            'location_id': wh.lot_stock_id.id, 'location_dest_id': transit.id,
            'move_ids': [Command.create({'product_id': product.id, 'product_uom': ton.id,
                'product_uom_qty': 35, 'location_id': wh.lot_stock_id.id, 'location_dest_id': transit.id})]})
        loading.action_confirm()
        loading.action_assign()
        self.assertEqual(loading.move_ids.quantity, 0)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            loading.with_user(author).action_mg_open_internal_transport()
        release.with_user(reviewer).action_verify()
        self.assertEqual(balance(wh.lot_stock_id), 0)  # Document alone does not release stock.
        if package:
            self._finish_packaged(putaway, package, 35, 63)
        else:
            self._finish_stock(putaway, 98)
        self.assertEqual((balance(managed_input), balance(wh.lot_stock_id)), (0, 98))
        self.assertEqual(env['mg.transport.order'].search_count([('mg_internal_loading_id', '=', loading.id)]), 0)
        receiving = env['stock.picking'].create({'picking_type_id': destination.int_type_id.id,
            'location_id': transit.id, 'location_dest_id': destination.lot_stock_id.id,
            'move_ids': [Command.create({'product_id': product.id, 'product_uom': ton.id,
                'product_uom_qty': 35, 'location_id': transit.id, 'location_dest_id': destination.lot_stock_id.id,
                'move_orig_ids': [Command.link(loading.move_ids.id)], 'procure_method': 'make_to_order'})]})
        receiving.action_confirm()
        if package:
            self._finish_packaged(loading, package, 35)
            self.assertEqual(package.location_id, transit)
            self.assertEqual(receipt.move_line_ids.result_package_id, package)
            self.assertEqual(putaway.move_line_ids.package_id, package)
            self.assertEqual(putaway.move_line_ids.result_package_id, package)
            self.assertEqual(loading.move_line_ids.package_id, package)
        else:
            self._finish_stock(loading, 35)
        self.assertEqual((balance(wh.lot_stock_id), balance(transit), balance(destination.lot_stock_id)), (63, 35, 0))
        control = self._counts()
        action = loading.with_user(author).action_mg_open_internal_transport()
        order = env[action['res_model']].with_user(author).browse(action['res_id'])
        self.assertEqual(loading.with_user(author).action_mg_open_internal_transport()['res_id'], order.id)
        self.assertEqual(order.mg_internal_receiving_id, receiving)
        self.assertEqual(order.line_ids.mg_internal_move_line_id.move_id, loading.move_ids)
        self.assertFalse(order.invoice_id or order.route_id or order.mg_sale_order_id)
        self.assertEqual(self._counts(), control)

        return order, receiving, reviewer, before_tally, (wh.lot_stock_id, transit, destination.lot_stock_id), balance, package

    def test_one_purchase_from_port_discharge_to_native_partial_destination_receipt(self):
        order, receiving, reviewer, before_tally, locations, balance, _package = self._corridor_through_native_loading()
        env = self.env
        author = order.env.user

        def match():
            action = order.action_mg_capture_internal_receipt()
            return env[action['res_model']].with_user(author).browse(action['res_id'])

        self._finish_stock(receiving, 12)
        self.assertEqual(tuple(map(balance, locations)), (63, 23, 12))
        partial = match()
        self.assertEqual(partial.snapshot['totals'][0][2:], [35, 12, 23])
        with self.assertRaises(AccessError), self.cr.savepoint():
            partial.action_confirm_match()
        partial.with_user(reviewer).action_confirm_match()
        self._finish_stock(receiving.backorder_ids, 23)
        after_native = self._counts()
        complete = match()
        self.assertEqual(complete, match())
        complete.with_user(reviewer).action_confirm_match()
        self.assertEqual(complete.snapshot['totals'][0][2:], [35, 35, 0])
        self.assertEqual(tuple(map(balance, locations)), (63, 0, 35))
        self.assertEqual(self._counts(), after_native)
        for label in ('mg.transport.trip', 'mg.transport.pod', 'account.move', 'sale.order', 'mg.road.dispatch.plan'):
            self.assertEqual(after_native[label], before_tally[label])
        other = env['res.company'].create({'name': 'Synthetic Other Corridor Company'})
        outsider = new_test_user(env, login='corridor_outsider', company_id=other.id, company_ids=[Command.set(other.ids)],
            groups='stock.group_stock_user,mg_land_transport.group_transport_manager')
        with self.assertRaises(AccessError), self.cr.savepoint():
            order.with_user(outsider).with_context(allowed_company_ids=other.ids).action_mg_capture_internal_receipt()

    def test_internal_custody_from_original_port_receipt_with_no_departure(self):
        order, receiving, match_reviewer, before, locations, balance, package = (
            self._corridor_through_native_loading(packaged=True))
        env = self.env
        author = order.env.user
        author.group_ids = [Command.link(env.ref(xmlid).id) for xmlid in (
            'fleet.fleet_group_user', 'mg_address_fleet_precheck.group_package_volume',
            'mg_internal_custody.group_custody_reviewer')]
        reviewer = new_test_user(env, login='corridor_transport_reviewer', groups=(
            'mg_internal_dispatch_review.group_dispatch_reviewer,mg_land_transport.group_transport_manager,'
            'stock.group_stock_manager,fleet.fleet_group_user,mg_address_fleet_precheck.group_package_volume,'
            'mg_internal_custody.group_custody_reviewer'))
        company = order.company_id
        loading = order.mg_internal_loading_id
        plan = order.env['mg.road.dispatch.plan'].browse(order.action_mg_open_internal_plan()['res_id'])
        self.assertEqual(plan.stop_ids.mapped('kind'), ['load', 'unload'])
        self.assertEqual(plan.stop_ids.partner_id, loading.picking_type_id.warehouse_id.partner_id
                         | receiving.picking_type_id.warehouse_id.partner_id)
        self.assertEqual(plan.payload_kg, 35000)
        self.assertFalse(plan.authorization_id)
        company.sudo().mg_internal_map_enabled = True  # No real provider is contacted.
        plan.stop_ids.partner_id.sudo().mg_road_map_export_ok = True
        with patch('odoo.addons.mg_road_dispatch_plan.models.dispatch_plan.build_group_route',
                   return_value=(160000, 10800, [[43, 14], [44, 15]])) as mock:
            plan.sudo()._mg_measure_route('synthetic-only')
            mock.assert_called_once()
            self.assertEqual(mock.call_args.args[0], [
                (location.partner_id._display_address(without_company=True).strip(), 'YE')
                for location in (loading.picking_type_id.warehouse_id, receiving.picking_type_id.warehouse_id)
            ])
            self.assertNotEqual(*mock.call_args.args[0])
        self.assertEqual(plan.distance_km, 160)
        observation = env['mg.internal.road.measurement'].search([('plan_id', '=', plan.id)])
        self.assertEqual(observation.mapped('origin'), ['unattributed'])
        expiry = fields.Date.today() + timedelta(days=30)
        category = env['mg.driver.license.category'].create({
            'company_id': company.id, 'name': 'Synthetic corridor permit class', 'code': 'C6B'})
        company.sudo().mg_address_license_category_id = category
        brand = env['fleet.vehicle.model.brand'].create({'name': 'Corridor synthetic brand'})
        model = env['fleet.vehicle.model'].create({'name': 'Corridor synthetic model', 'brand_id': brand.id})
        truck = env['fleet.vehicle'].create({'model_id': model.id, 'company_id': company.id,
            'mg_readiness': 'ready', 'mg_max_weight_kg': 35000, 'mg_max_volume_m3': 20, 'mg_permit_expiry': expiry})
        driver = env['mg.transport.driver'].create({'company_id': company.id, 'available': True,
            'partner_id': env['res.partner'].create({'name': 'Corridor synthetic driver'}).id,
            'license_number': 'C6B-SYN', 'license_expiry': expiry, 'license_category_ids': [Command.set(category.ids)]})
        start = fields.Datetime.now() + timedelta(hours=1)
        wizard = order.env['mg.address.trip.draft.wizard'].create({
            'company_id': company.id, 'plan_id': plan.id, 'vehicle_id': truck.id, 'driver_id': driver.id,
            'planned_start': start, 'planned_end': start + timedelta(hours=8)})
        trip = order.env['mg.transport.trip'].browse(wizard.action_create_draft()['res_id'])
        self.assertEqual(wizard.action_create_draft()['res_id'], trip.id)
        self.assertFalse(trip.route_id)
        counts = self._counts()
        trip.action_mg_import_internal_loads()
        self.assertEqual(trip.load_ids.mg_loading_move_line_id, loading.move_line_ids)
        volume = order.env['mg.address.package.volume'].create({'trip_id': trip.id, 'picking_id': loading.id,
            'package_id': package.id, 'measured_at': fields.Datetime.now(), 'volume_m3': 20, 'reference': 'SYN-C6B-VOLUME'})
        volume.with_user(reviewer).action_verify()
        action = trip.action_mg_open_internal_review()
        review = trip.env[action['res_model']].browse(action['res_id'])
        review.with_user(reviewer).action_review()
        with self.assertRaisesRegex(ValidationError, 'disabled'), self.cr.savepoint():
            trip.action_mg_assign_reviewed_internal()
        company.sudo().mg_internal_assignment_enabled = True
        self.assertTrue(trip.action_mg_assign_reviewed_internal())
        self.assertEqual(trip.mg_internal_assignment_review_id, review)
        custody = trip.env['mg.internal.loading.custody'].create({
            'trip_id': trip.id, 'reference': 'SYN-C6B-HANDOVER', 'observed_at': fields.Datetime.now(),
            'observed_kg': 35000, 'observed_package_ids': [Command.set(package.ids)]})
        with self.assertRaises(AccessError), self.cr.savepoint():
            custody.action_verify()
        with self.assertRaisesRegex(ValidationError, 'not marked ready'), self.cr.savepoint():
            truck.sudo().mg_readiness = 'blocked'
            custody.with_user(reviewer).action_verify()
        self.assertTrue(custody.with_user(reviewer).action_verify())
        self.assertFalse(trip.actual_start)
        with self.assertRaisesRegex(ValidationError, 'cannot yet be assigned or dispatched'), self.cr.savepoint():
            trip.action_start()
        self.assertEqual(trip.state, 'assigned')
        self.assertFalse(trip.actual_start or trip.actual_end)
        self.assertEqual(tuple(map(balance, locations)), (63, 35, 0))
        self.assertEqual(self._counts(), counts)

        self._finish_packaged(receiving, package, 35)
        self.assertEqual(package.location_id, locations[-1])
        with self.assertRaisesRegex(ValidationError, 'destination receipt'), self.cr.savepoint():
            custody.with_user(reviewer).action_verify()
        action = order.action_mg_capture_internal_receipt()
        match = order.env[action['res_model']].browse(action['res_id'])
        match.with_user(match_reviewer).action_confirm_match()
        self.assertEqual(match.snapshot['totals'][0][2:], [35, 35, 0])
        self.assertFalse(trip.actual_start or trip.actual_end)
        self.assertEqual(tuple(map(balance, locations)), (63, 0, 35))
        after = self._counts()
        for label in ('stock.picking', 'stock.move'):
            self.assertEqual(after[label], counts[label])
        for label in ('mg.transport.pod', 'account.move', 'sale.order', 'mg.road.trip.fare'):
            self.assertEqual(after[label], before[label])
