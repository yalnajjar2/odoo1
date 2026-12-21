"""Run with odoo-bin shell on a disposable clone only, Odoo 19 Community.

The fixtures are committed so that two actual PostgreSQL sessions can see them.
Discard the clone after execution. The name suffix is required as a guard.
"""
from base64 import b64encode
from datetime import timedelta

from odoo import Command, api, fields
from odoo.exceptions import LockError, ValidationError
from odoo.tests import new_test_user

assert env.cr.dbname.endswith('_port_race'), 'Use a disposable probe database'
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

putaway.move_ids.with_user(actor).write({
    'mg_port_allocation_id': allocation.id, 'mg_port_release_id': release.id,
})
release.with_user(actor).action_verify()
ids = (putaway.id, release.id, actor.id, p.id, w.lot_stock_id.id)
env.cr.commit()
registry = env.registry

def expect(fnc, error):
    try:
        fnc()
    except error:
        return
    raise AssertionError(f'Expected {error.__name__}')

def perform(db):
    finish(db['stock.picking'].browse(ids[0]), 98)

def withdraw(db):
    db['mg.port.documentary.release'].browse(ids[1]).with_user(ids[2])._withdraw('Synthetic concurrent withdrawal')

with registry.cursor() as left, registry.cursor() as right:
    a, b = api.Environment(left, env.uid, {}), api.Environment(right, env.uid, {})
    left.execute('SELECT pg_backend_pid()')
    right.execute('SELECT pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    perform(a)
    expect(lambda: withdraw(b), LockError)
    right.rollback()
    left.rollback()
    print('PUTAWAY_LOCK_BLOCKS_SIMULTANEOUS_WITHDRAWAL')

with registry.cursor() as left, registry.cursor() as right:
    a, b = api.Environment(left, env.uid, {}), api.Environment(right, env.uid, {})
    withdraw(a)
    expect(lambda: perform(b), LockError)
    right.rollback()
    left.commit()
    print('WITHDRAWAL_LOCK_BLOCKS_SIMULTANEOUS_PUTAWAY')

with registry.cursor() as check:
    db = api.Environment(check, env.uid, {})
    expect(lambda: perform(db), ValidationError)
    check.rollback()
with registry.cursor() as check:
    db = api.Environment(check, env.uid, {})
    assert db['stock.picking'].browse(ids[0]).state != 'done'
    assert db['mg.port.documentary.release'].browse(ids[1]).state == 'withdrawn'
    assert db['stock.quant']._get_available_quantity(
        db['product.product'].browse(ids[3]), db['stock.location'].browse(ids[4]), strict=True) == 0
    print('RETRY_AFTER_WITHDRAWAL_DENIED_AND_STOCK_REMAINS_ZERO')
