from datetime import timedelta

from psycopg2.errors import UniqueViolation

from odoo import fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestBunkerStockMovement(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        kind = e['mg.vessel.type'].create({'name': 'Bunker movement test type'})
        cls.vessel, cls.other = e['mg.vessel'].create([
            {'name': 'Vessel for movement ' + s, 'code': 'BMT-' + s, 'vessel_type_id': kind.id}
            for s in ('A', 'B')])
        port = e['mg.location'].create({'name': 'Movement reference port', 'code': 'BMT-PORT', 'country_id': e.ref('base.my').id})
        start = fields.Datetime.now()
        cls.voyage, cls.other_voyage = e['mg.voyage'].create([
            {'name': 'Bunker audit ' + v.code, 'vessel_id': v.id, 'origin_id': port.id,
             'destination_id': port.id, 'planned_start': start, 'planned_end': start + timedelta(days=1)}
            for v in (cls.vessel, cls.other)])
        cls.kg = e.ref('uom.product_uom_kgm')
        cls.product = e['product.product'].create({'name': 'Movement fuel', 'uom_id': cls.kg.id, 'is_storable': True})
        cls.shore, cls.first, cls.second = e['stock.location'].create([
            {'name': 'Movement location ' + n, 'usage': 'internal', 'company_id': e.company.id}
            for n in ('Shore', 'Tank A', 'Tank B')])
        cls.manager = new_test_user(e, login='fuel_move_manager',
             groups='mg_logistics_core.group_logistics_manager,stock.group_stock_manager')
        cls.reader = new_test_user(e, login='fuel_move_reader',
             groups='mg_logistics_core.group_logistics_user,stock.group_stock_user,mg_maritime_security.group_vessel_restricted')
        cls.reader.mg_allowed_vessel_ids = cls.other
        cls.tank1, cls.tank2 = e['mg.bunker.tank'].with_user(cls.manager).create([
            {'name': 'Tank ' + suffix, 'code': 'BM-' + suffix, 'vessel_id': cls.vessel.id,
             'product_id': cls.product.id, 'capacity': 100, 'uom_id': cls.kg.id,
             'inventory_location_id': location.id, 'specification_reference': 'Synthetic movement diagram'}
            for suffix, location in (('A', cls.first), ('B', cls.second))])

    def _move(self, origin, destination, qty, done=True):
        move = self.env['stock.move'].create({
            'product_id': self.product.id, 'product_uom': self.kg.id, 'product_uom_qty': qty,
            'location_id': origin.id, 'location_dest_id': destination.id,
        })
        if done:
            move._action_confirm()
            move._action_assign()
            move.quantity = qty
            move.picked = True
            move._action_done()
        return move

    def _registry(self):
        return self.env['mg.bunker.stock.movement'].with_user(self.manager)

    def test_native_inbound_transfer_and_outbound_linking(self):
        self.env['stock.quant']._update_available_quantity(self.product, self.shore, 40)
        moves = [self._move(self.shore, self.first, 25), self._move(self.first, self.second, 15),
                 self._move(self.second, self.shore, 5)]
        stock_before = self.env['stock.move'].search_count([])
        # Accounting is optional for this addon; the combined test profile installs it.
        journal = self.env['account.move'] if 'account.move' in self.env else None
        account_before = journal.search_count([]) if journal is not None else None
        recs = self._registry().create([{'move_id': m.id, 'voyage_id': self.voyage.id} for m in moves])
        self.assertEqual(recs.mapped('kind'), ['inbound', 'transfer', 'outbound'])
        self.assertEqual(recs.mapped('quantity_kg'), [25.0, 15.0, 5.0])
        self.assertEqual(recs[1].source_tank_id, self.tank1)
        self.assertEqual(recs[1].destination_tank_id, self.tank2)
        self.assertEqual(self.env['stock.move'].search_count([]), stock_before)
        if journal is not None:
            self.assertEqual(journal.search_count([]), account_before)
        with self.assertRaises(UniqueViolation):
            self._registry().create({'move_id': moves[1].id, 'voyage_id': self.voyage.id})
        with self.assertRaises(UserError):
            self.voyage.write({'vessel_id': self.other.id})

    def test_link_rejects_invalid_or_forged_inputs(self):
        draft = self._move(self.shore, self.first, 5, done=False)
        with self.assertRaises(ValidationError):
            self._registry().create({'move_id': draft.id, 'voyage_id': self.voyage.id})
        self.env['stock.quant']._update_available_quantity(self.product, self.shore, 5)
        done = self._move(self.shore, self.first, 5)
        with self.assertRaises(ValidationError):
            self._registry().create({'move_id': done.id, 'voyage_id': self.other_voyage.id})
        with self.assertRaises(AccessError):
            self._registry().with_context(default_quantity_kg=100).create({'move_id': done.id, 'voyage_id': self.voyage.id})
        with self.assertRaises(AccessError):
            self._registry().create({'move_id': done.id, 'voyage_id': self.voyage.id, 'quantity_kg': 100})

    def test_vessel_rule_hides_links_from_stock_reader(self):
        self.env['stock.quant']._update_available_quantity(self.product, self.shore, 5)
        done = self._move(self.shore, self.first, 5)
        rec = self._registry().create({'move_id': done.id, 'voyage_id': self.voyage.id})
        with self.assertRaises(AccessError):
            rec.with_user(self.reader).read(['quantity_kg'])
        self.assertNotIn(rec.id, self.env['mg.bunker.stock.movement'].with_user(self.reader).search([]).ids)
        view = self._registry().get_view(self.env.ref('mg_bunker_stock.movement_form').id, 'form')
        self.assertIn('move_id', view['arch'])
