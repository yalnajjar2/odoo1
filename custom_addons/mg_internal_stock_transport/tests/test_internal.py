from odoo import Command
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestInternalTransportDraft(TransactionCase):

    def test_two_native_transfers_one_draft_without_sale_or_duplicate_stock(self):
        e = self.env
        company = e.company
        groups = 'mg_land_transport.group_transport_manager,stock.group_stock_manager'
        user = new_test_user(e, login='synthetic_internal_dispatch', groups=groups)
        incomplete = new_test_user(e, login='synthetic_internal_dispatch_no_inventory',
                                   groups='mg_land_transport.group_transport_manager')
        country = e.ref('base.ye')
        site_a, site_b = e['res.partner'].create([
            {'name': name, 'street': street, 'country_id': country.id}
            for name, street in (('Synthetic Port', 'Test loading street'), ('Synthetic Inland', 'Test receiving street'))
        ])
        a, b = e['stock.warehouse'].create([
            {'name': site.name, 'code': code, 'company_id': company.id, 'partner_id': site.id}
            for site, code in ((site_a, 'SYPA'), (site_b, 'SYIB'))
        ])
        transit = e['stock.location'].create({'name': 'Synthetic owned transit', 'usage': 'transit',
                                              'company_id': company.id})
        tonne = e.ref('uom.product_uom_ton')
        p = e['product.product'].create({'name': 'Synthetic steel', 'uom_id': tonne.id, 'is_storable': True})
        e['stock.quant']._update_available_quantity(p, a.lot_stock_id, 98)

        def transfer(warehouse, src, dest, origin=False):
            values = {'product_id': p.id, 'product_uom': tonne.id, 'product_uom_qty': 35,
                      'location_id': src.id, 'location_dest_id': dest.id}
            if origin:
                values |= {'move_orig_ids': [Command.link(origin.id)], 'procure_method': 'make_to_order'}
            result = e['stock.picking'].create({
                'picking_type_id': warehouse.int_type_id.id, 'location_id': src.id, 'location_dest_id': dest.id,
                'move_ids': [Command.create(values)],
            })
            result.action_confirm()
            return result

        def finish(picking):
            picking.action_assign()
            picking.move_ids.quantity = 35
            picking.move_ids.picked = True
            picking.with_context(skip_backorder=True).button_validate()
            self.assertEqual(picking.state, 'done')

        def on_hand(loc):
            return sum(e['stock.quant'].search([('product_id', '=', p.id), ('location_id', '=', loc.id)]).mapped('quantity'))

        loading = transfer(a, a.lot_stock_id, transit)
        inbound = transfer(b, transit, b.lot_stock_id, loading.move_ids)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            loading.with_user(user).action_mg_open_internal_transport()
        finish(loading)
        self.assertEqual((on_hand(a.lot_stock_id), on_hand(transit), on_hand(b.lot_stock_id)), (63, 35, 0))
        with self.assertRaises(AccessError):
            loading.with_user(incomplete).action_mg_open_internal_transport()
        records = ('stock.move', 'stock.picking', 'sale.order', 'account.move', 'mg.transport.trip', 'mg.transport.route')
        counts = {name: e[name].search_count([]) for name in records}
        order = e['mg.transport.order'].with_user(user).browse(loading.with_user(user).action_mg_open_internal_transport()['res_id'])
        self.assertEqual(order.id, loading.with_user(user).action_mg_open_internal_transport()['res_id'])
        self.assertEqual(order.state, 'draft')
        self.assertFalse(order.invoice_id or order.mg_sale_order_id or order.mg_loading_sale_id or order.route_id)
        self.assertEqual(order.mg_internal_receiving_id, inbound)
        self.assertEqual(order.mg_internal_origin_address, site_a.contact_address)
        self.assertEqual(order.mg_internal_destination_address, site_b.contact_address)
        self.assertEqual(order.line_ids.mg_internal_move_line_id, loading.move_line_ids)
        self.assertEqual(order.line_ids.quantity, 35)
        self.assertEqual(order.line_ids.unit_weight_kg * order.line_ids.quantity, 35000)
        self.assertEqual(order.line_ids.mg_internal_mass_state, 'verified')
        self.assertEqual({name: e[name].search_count([]) for name in records}, counts)
        with self.assertRaises(AccessError):
            order.write({'invoice_id': False})
        with self.assertRaises(UserError), self.cr.savepoint():
            order.action_submit()
        self.assertFalse(e['mg.transport.order'].with_user(incomplete).search([('id', '=', order.id)]))
        finish(inbound)
        self.assertEqual((on_hand(a.lot_stock_id), on_hand(transit), on_hand(b.lot_stock_id)), (63, 0, 35))
        self.assertEqual(order.id, loading.with_user(user).action_mg_open_internal_transport()['res_id'])
