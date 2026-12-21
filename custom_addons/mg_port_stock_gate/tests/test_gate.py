from base64 import b64encode
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPortStockGate(TransactionCase):

    def test_native_input_to_stock_gate(self):
        env = self.env
        w = env['stock.warehouse'].create({'name': 'Synthetic Port Two-Step', 'code': 'PTST', 'reception_steps': 'two_steps', 'company_id': env.company.id})
        assert not w.wh_input_stock_loc_id.parent_path.startswith(w.lot_stock_id.parent_path)
        ton = env.ref('uom.product_uom_ton')
        p = env['product.product'].create({'name': 'Synthetic Steel', 'is_storable': True, 'uom_id': ton.id})
        vendor, buyer = env['res.partner'].create([{'name': 'Synthetic Supplier'}, {'name': 'Synthetic Customer'}])
        origin, dest = env['mg.location'].create([{'name': 'Synthetic Export', 'code': 'PSEX', 'kind': 'port', 'country_id': env.ref('base.ye').id}, {'name': 'Synthetic Import', 'code': 'PSIM', 'kind': 'port', 'country_id': env.ref('base.ye').id}])
        w.mg_port_control_input = True
        actor = new_test_user(env, login="port_probe_manager", groups="mg_logistics_core.group_logistics_manager,stock.group_stock_manager,purchase.group_purchase_manager")
        ship = env['mg.shipment'].with_user(actor).create({'partner_id': vendor.id, 'origin_id': origin.id, 'destination_id': dest.id, 'mg_port_warehouse_id': w.id, 'leg_ids': [Command.create({'name': 'Sea', 'mode': 'sea', 'origin_id': origin.id, 'destination_id': dest.id})], 'line_ids': [Command.create({'name': 'Steel', 'product_id': p.id, 'uom_id': ton.id, 'quantity': 100})]})
        po = env['purchase.order'].create({'partner_id': vendor.id, 'picking_type_id': w.in_type_id.id, 'order_line': [Command.create({'product_id': p.id, 'product_qty': 98, 'product_uom_id': ton.id, 'price_unit': 500})]})
        before_trips = env['mg.transport.trip'].search_count([])
        po.button_confirm()
        allocation = env['mg.port.goods.allocation'].with_user(actor).create({
            'shipment_line_id': ship.line_ids.id, 'purchase_line_id': po.order_line.id, 'quantity': 98,
        })
        writer = new_test_user(env, login='probe_release_writer', groups='mg_logistics_core.group_logistics_user')
        docs = {}
        for kind in ('customs', 'delivery', 'bl'):
            attachment = env['ir.attachment'].create({'name': 'Synthetic ' + kind, 'datas': b64encode(kind.encode()),
                                                       'res_model': 'mg.shipment', 'res_id': ship.id})
            docs[kind] = env['mg.shipment.document'].with_user(writer).create({
                'shipment_id': ship.id, 'name': kind, 'document_type': kind, 'attachment_id': attachment.id,
            })
        now = fields.Datetime.now()
        release = env['mg.port.documentary.release'].with_user(writer).create({
            'leg_id': ship.leg_ids.id, 'authority': 'Test Issuer', 'external_reference': 'PROBE-REL',
            'issued_at': now - timedelta(hours=1), 'valid_until': now + timedelta(hours=1),
            'customs_id': docs['customs'].id, 'delivery_id': docs['delivery'].id, 'transport_id': docs['bl'].id,
        })
        incoming = po.picking_ids.filtered(lambda p: p.picking_type_code == 'incoming')
        assert len(incoming) == 1

        def finish(picking, quantity):
            picking.action_assign()
            if picking.move_ids.quantity != quantity:
                picking.move_ids.quantity = quantity
            picking.move_ids.picked = True
            picking.with_context(skip_backorder=True).button_validate()
            assert picking.state == 'done', picking.state

        def available(location):
            return env['stock.quant']._get_available_quantity(p, location, strict=True)

        finish(incoming, 98)
        putaway = incoming.move_ids.move_dest_ids.picking_id
        assert len(putaway) == 1, putaway
        assert incoming.location_dest_id == putaway.location_id == w.wh_input_stock_loc_id
        assert putaway.location_dest_id == w.lot_stock_id
        assert incoming.move_ids in putaway.move_ids.move_orig_ids
        # The native put-away may already reserve all 98 at Input; balance is on hand, not unreserved.
        assert sum(env['stock.quant'].search([('product_id', '=', p.id), ('location_id', '=', w.wh_input_stock_loc_id.id)]).mapped('quantity')) == 98
        assert available(w.lot_stock_id) == 0
        sale = env['sale.order'].create({'partner_id': buyer.id, 'warehouse_id': w.id, 'order_line': [Command.create({'product_id': p.id, 'product_uom_qty': 35, 'price_unit': 600})]})
        sale.action_confirm()
        sale.picking_ids.action_assign()
        assert sale.picking_ids.move_ids.quantity == 0
        transit = env['stock.location'].create({'name': 'Synthetic Road Transit', 'usage': 'transit', 'company_id': env.company.id})
        tr = env['stock.picking'].create({'picking_type_id': w.int_type_id.id, 'location_id': w.lot_stock_id.id, 'location_dest_id': transit.id, 'move_ids': [Command.create({'product_id': p.id, 'product_uom': ton.id, 'product_uom_qty': 35, 'location_id': w.lot_stock_id.id, 'location_dest_id': transit.id})]})
        tr.action_confirm()
        tr.action_assign()
        assert tr.move_ids.quantity == 0
        assert not sale.picking_ids.move_ids.move_line_ids and not tr.move_ids.move_line_ids
        with self.assertRaises(ValidationError), self.cr.savepoint():
            finish(putaway, 98)
        putaway.move_ids.with_user(actor).write({'mg_port_allocation_id': allocation.id, 'mg_port_release_id': release.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            finish(putaway, 98)
        release.with_user(actor).action_verify()
        assert available(w.lot_stock_id) == 0
        clerk = new_test_user(env, login='synthetic_inventory_clerk', groups='stock.group_stock_user')
        with self.assertRaises(AccessError), self.cr.savepoint():
            putaway.move_ids.with_user(clerk).write({'mg_port_release_id': False})
        quant = env['stock.quant'].search([('product_id', '=', p.id), ('location_id', '=', w.wh_input_stock_loc_id.id)])
        with self.assertRaisesRegex(ValidationError, 'adjustments are disabled'), self.cr.savepoint():
            quant.with_user(actor).with_context(inventory_mode=True).write({'inventory_quantity_auto_apply': 99})
        release.with_user(actor)._withdraw('Synthetic authority corrected the documents')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            finish(putaway, 98)
        self.assertEqual(available(w.lot_stock_id), 0)
        replacement = env['mg.port.documentary.release'].with_user(writer).create({
            'leg_id': ship.leg_ids.id, 'authority': 'Test Issuer', 'external_reference': 'PROBE-REPLACEMENT',
            'issued_at': now - timedelta(hours=1), 'valid_until': now + timedelta(hours=1),
            'customs_id': docs['customs'].id, 'delivery_id': docs['delivery'].id, 'transport_id': docs['bl'].id,
        })
        replacement.with_user(actor).action_verify()
        putaway.move_ids.with_user(actor).write({'mg_port_release_id': replacement.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            finish(putaway, 97)
        finish(putaway, 98)
        with self.assertRaises(AccessError):
            putaway.move_ids.with_user(actor).write({'mg_port_release_id': False})
        for line in (incoming.move_ids.move_line_ids, putaway.move_ids.move_line_ids):
            with self.assertRaisesRegex(ValidationError, 'documented correction'), self.cr.savepoint():
                line.with_user(actor).write({'quantity': 1})
        self.assertEqual(env['mg.transport.trip'].search_count([]), before_trips)
        sale.action_cancel()
        assert available(w.lot_stock_id) >= 63
        tr.action_assign()
        assert tr.move_ids.quantity == 35
        finish(tr, 35)
        assert available(w.lot_stock_id) == 63, available(w.lot_stock_id)
        assert available(transit) == 35
        self.assertEqual(sum(tr.move_ids.mapped('quantity')), 35)
