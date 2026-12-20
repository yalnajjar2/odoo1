from datetime import timedelta
from uuid import uuid4

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestBunkerHistoricalComparison(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.manager = new_test_user(e, login='rob_history_manager',
            groups='stock.group_stock_manager,mg_logistics_core.group_logistics_manager')
        cls.reader = new_test_user(e, login='rob_history_reader',
            groups='mg_logistics_core.group_logistics_manager')
        cls.now = fields.Datetime.now()
        cls.cutoff = cls.now - timedelta(days=1)
        cls.start = cls.now - timedelta(days=3)
        kind = e['mg.vessel.type'].create({'name': 'ROB history test type'})
        vessel = e['mg.vessel'].create({'name': 'History test vessel', 'code': 'ROB-HIST', 'vessel_type_id': kind.id})
        cls.kg = e.ref('uom.product_uom_kgm')
        cls.product = e['product.product'].create({'name': 'ROB test fuel', 'uom_id': cls.kg.id, 'is_storable': True})
        cls.shore, cls.loc_a, cls.loc_b = e['stock.location'].create([
            {'name': 'ROB test ' + n, 'usage': 'internal', 'company_id': e.company.id}
            for n in ('shore', 'A', 'B')])
        cls.a, cls.b = e['mg.bunker.tank'].with_user(cls.manager).create([
            {'name': 'ROB tank ' + n, 'code': 'ROB-' + n, 'vessel_id': vessel.id, 'product_id': cls.product.id,
             'capacity': 100, 'uom_id': cls.kg.id, 'specification_reference': 'Test drawing',
             'book_history_from': cls.start, 'inventory_location_id': loc.id}
            for n, loc in (('A', cls.loc_a), ('B', cls.loc_b))])

    def _actual(self, source, destination, qty, when):
        move = self.env['stock.move'].create({
            'product_id': self.product.id, 'product_uom': self.kg.id, 'product_uom_qty': qty,
            'location_id': source.id, 'location_dest_id': destination.id,
        })
        move._action_confirm()
        move._action_assign()
        move.quantity = qty
        move.picked = True
        move._action_done()
        # Backdate deliberately only in the synthetic fixture.
        move.date = when
        return move

    def _reading(self, tank, **kw):
        return self.env['mg.bunker.reading'].with_user(self.manager).create({
            'tank_id': tank.id, 'client_reference': str(uuid4()), 'observed_at': self.cutoff, 'quantity': 20, **kw})

    def test_cutoff_partial_flows_and_single_transfer(self):
        self.env['stock.quant']._update_available_quantity(self.product, self.shore, 70)
        before = self.cutoff - timedelta(hours=1)
        after = self.cutoff + timedelta(hours=1)
        self._actual(self.shore, self.loc_a, 20, before)
        self._actual(self.shore, self.loc_a, 12, before)
        self._actual(self.loc_a, self.loc_b, 10, before)
        self._actual(self.loc_a, self.shore, 2, self.cutoff)
        child = self.env['stock.location'].create({
            'name': 'Non-tank child location', 'usage': 'internal',
            'company_id': self.env.company.id, 'location_id': self.loc_a.id})
        self._actual(self.shore, child, 4, before)
        self._actual(self.shore, self.loc_a, 7, after)
        self._actual(self.loc_a, self.shore, 3, after)
        self.assertEqual(self.a.book_balance, 24)
        count = self.env['stock.move'].search_count([])
        # Accounting is optional for this addon; the combined test profile installs it.
        journal = self.env['account.move'] if 'account.move' in self.env else None
        ledgers = journal.search_count([]) if journal is not None else None
        a, b = self._reading(self.a, quantity=19), self._reading(self.b, quantity=10)
        self.assertEqual(a.stock_comparison_state, 'available')
        self.assertEqual(a.book_quantity_at_observation, 20)
        self.assertEqual(a.observation_variance, -1)
        self.assertEqual(a.stock_review_indicator, "short")
        self.assertEqual(b.book_quantity_at_observation, 10)
        self.assertEqual(b.observation_variance, 0)
        self.assertEqual(b.stock_review_indicator, "matched")
        self.assertEqual(self.env['stock.move'].search_count([]), count)
        if journal is not None:
            self.assertEqual(journal.search_count([]), ledgers)

    def test_correction_supersedes_prior_comparison(self):
        original = self._reading(self.a, quantity=0)
        fixed = self._reading(self.a, quantity=2, correction_of_id=original.id, correction_reason='Fixture re-check')
        self.assertEqual(original.stock_comparison_state, 'obsolete')
        self.assertEqual(fixed.stock_comparison_state, 'available')
        self.assertEqual(fixed.observation_variance, 2)
        self.assertFalse(original.stock_review_indicator)
        self.assertEqual(fixed.stock_review_indicator, 'over')

    def test_sub_rounding_variance_is_not_an_operational_exception(self):
        sub_rounding = self.kg.rounding / 4
        reading = self._reading(self.a, quantity=sub_rounding)
        self.assertEqual(reading.stock_comparison_state, 'available')
        self.assertAlmostEqual(reading.observation_variance, sub_rounding)
        self.assertEqual(reading.stock_review_indicator, 'matched')
        unavailable = self._reading(self.a, observed_at=self.start - timedelta(hours=1))
        self.assertFalse(unavailable.stock_review_indicator)
        with self.assertRaises(AccessError):
            reading.with_user(self.reader).read(['stock_review_indicator'])

    def test_unverified_history_and_unauthorized_user(self):
        self.assertEqual(self._reading(self.a, observed_at=self.start - timedelta(hours=1)).stock_comparison_state, 'pending')
        self.assertEqual(self._reading(self.a, observed_at=self.now + timedelta(hours=1)).stock_comparison_state, 'future')
        with self.assertRaises(AccessError):
            self.a.with_user(self.reader).write({'book_history_from': self.start})
        reading = self._reading(self.a)
        with self.assertRaises(AccessError):
            reading.with_user(self.reader).read(['book_quantity_at_observation'])
