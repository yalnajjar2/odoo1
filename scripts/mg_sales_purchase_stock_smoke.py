import json

from odoo import Command, fields
from odoo.tests.common import new_test_user

assert env.cr.dbname.startswith('mg_combo_') and env.cr.dbname.endswith('_test'), 'Isolated test database required'

required = {'mg_sale_land_transport', 'purchase_stock', 'sale_stock', 'stock'}
installed = set(env['ir.module.module'].search([('name', 'in', list(required)), ('state', '=', 'installed')]).mapped('name'))
assert installed == required, installed

company = env.company
warehouse = env['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
assert warehouse
stockloc = warehouse.lot_stock_id
target = env['stock.location'].create({'name': 'MG validation bin', 'location_id': stockloc.id, 'usage': 'internal', 'company_id': company.id})
product = env['product.product'].create({'name': 'MG validation stock item', 'type': 'consu', 'is_storable': True})
vendor = env['res.partner'].create({'name': 'MG validation vendor', 'street': 'Supplier address 1'})
customer = env['res.partner'].create({'name': 'MG validation customer', 'street': 'Delivery address 2'})
purchase = env['purchase.order'].create({
    'partner_id': vendor.id, 'picking_type_id': warehouse.in_type_id.id,
    'order_line': [Command.create({'product_id': product.id, 'product_qty': 5, 'price_unit': 12, 'date_planned': fields.Datetime.now()})],
})
purchase.button_confirm()
if purchase.state == 'to approve':
    purchase.button_approve()
receipt = purchase.picking_ids
assert purchase.state == 'purchase' and len(receipt) == 1, (purchase.state, receipt)
assert receipt.move_ids.product_uom_qty == 5

def validate(picking, quantity):
    picking.action_assign()
    move = picking.move_ids
    move.quantity = quantity
    move.picked = True
    picking.button_validate()
    assert picking.state == 'done', picking.state

validate(receipt, 5)
def balance(loc):
    return env['stock.quant']._get_available_quantity(product, loc, strict=True)

assert balance(stockloc) == 5
transfer = env['stock.picking'].create({
    'picking_type_id': warehouse.int_type_id.id, 'location_id': stockloc.id, 'location_dest_id': target.id,
    'move_ids': [Command.create({'product_id': product.id, 'product_uom_qty': 2, 'product_uom': product.uom_id.id,
        'location_id': stockloc.id, 'location_dest_id': target.id})],
})
transfer.action_confirm()
validate(transfer, 2)
assert balance(stockloc) == 3 and balance(target) == 2

dispatcher = new_test_user(env, login='mg_combo_dispatcher',
    groups='sales_team.group_sale_salesman,mg_land_transport.group_transport_user')
loc = env['mg.location'].create([{'name': k, 'code': k, 'country_id': env.ref('base.ye').id} for k in ('MGCOMBO-A', 'MGCOMBO-B')])
route = env['mg.transport.route'].create({'name': 'Validated route', 'origin_id': loc[0].id, 'destination_id': loc[1].id})
sale = env['sale.order'].create({
    'partner_id': customer.id, 'partner_shipping_id': customer.id, 'user_id': dispatcher.id,
    'warehouse_id': warehouse.id,
    'order_line': [Command.create({'product_id': product.id, 'product_uom_qty': 1})],
})
sale.action_confirm()
delivery = sale.picking_ids
assert len(delivery) == 1 and len(delivery.move_ids) == 1, delivery
snapshot = (env['stock.picking'].search_count([]), env['stock.move'].search_count([]), env['account.move'].search_count([]), delivery.state, delivery.move_ids.product_uom_qty, balance(stockloc), balance(target))

def request():
    return env['mg.sale.land.transport.wizard'].with_user(dispatcher).create(
        {'sale_order_id': sale.id, 'route_id': route.id}).action_create_transport()['res_id']

tid = request()
assert request() == tid
order = env['mg.transport.order'].browse(tid)
assert order.state == 'draft' and order.mg_sale_order_id == sale and order.mg_delivery_partner_id == customer
assert not order.invoice_id
assert (env['stock.picking'].search_count([]), env['stock.move'].search_count([]), env['account.move'].search_count([]), delivery.state, delivery.move_ids.product_uom_qty, balance(stockloc), balance(target)) == snapshot
validate(delivery, 1)
assert balance(stockloc) == 2 and balance(target) == 2
print(json.dumps({'native_purchase_receipt': receipt.state, 'native_internal_transfer': transfer.state, 'native_sales_delivery': delivery.state,
    'one_road_order': True, 'road_status': order.state, 'no_extra_movement_or_invoice': True, 'final_stock': [2, 2]}, ensure_ascii=False))
env.cr.rollback()
