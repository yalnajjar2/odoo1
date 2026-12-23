from datetime import timedelta
from uuid import uuid4
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged, new_test_user


@tagged('post_install', '-at_install')
class TestBunkerStockComparison(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.root = cls.env['stock.location'].create({'name': 'Synthetic vessel stores', 'usage': 'internal', 'company_id': cls.env.company.id})
        cls.location = cls.env['stock.location'].create({'name': 'Synthetic fuel tank', 'usage': 'internal', 'location_id': cls.root.id, 'company_id': cls.env.company.id})
        kind = cls.env['mg.vessel.type'].create({'name': 'Synthetic stock comparison type'})
        cls.vessel = cls.env['mg.vessel'].create({'name': 'Stock comparison vessel', 'code': 'BS-1', 'vessel_type_id': kind.id, 'stock_location_id': cls.root.id})
        cls.product = cls.env['product.product'].create({'name': 'Synthetic tracked fuel', 'is_storable': True, 'uom_id': cls.env.ref('uom.product_uom_kgm').id})
        cls.tank = cls.env['mg.bunker.tank'].create({'name': 'Synthetic mapped tank', 'code': 'BS-T1', 'vessel_id': cls.vessel.id, 'product_id': cls.product.id, 'capacity': 100, 'uom_id': cls.product.uom_id.id, 'specification_reference': 'Synthetic test drawing'})
        cls.operator = new_test_user(cls.env, login='bunker_stock_operator', groups='mg_logistics_core.group_logistics_manager,mg_maritime_security.group_fleet_wide,stock.group_stock_user')
        cls.binding = cls.env['mg.bunker.stock.binding'].with_user(cls.operator).create({'tank_id': cls.tank.id, 'location_id': cls.location.id})
        cls.reading = cls.env['mg.bunker.reading'].with_user(cls.operator).create({'tank_id': cls.tank.id, 'client_reference': str(uuid4()), 'quantity': 32, 'observed_at': fields.Datetime.now()})

    def test_native_owned_and_consigned_quantities_and_immutable_result(self):
        owner = self.env['res.partner'].create({'name': 'Synthetic consigned fuel owner'})
        quant = self.env['stock.quant']
        quant._update_available_quantity(self.product, self.location, 20)
        quant._update_available_quantity(self.product, self.location, 7, owner_id=owner)
        model = self.env['mg.bunker.stock.comparison'].with_user(self.operator)
        stock_count = self.env['stock.move'].search_count([])
        row = model.browse(model.capture(self.binding.id, self.reading.id, 'Synthetic comparison'))
        self.assertEqual(row.owned_quantity, 20)
        self.assertEqual(row.consigned_quantity, 7)
        self.assertEqual(row.variance, 5)
        self.assertEqual(row.actor_id, self.operator)
        self.assertEqual(self.env['stock.move'].search_count([]), stock_count)
        quant._update_available_quantity(self.product, self.location, 2)
        self.assertEqual(row.owned_quantity, 20)
        with self.assertRaises(UserError):
            row.write({'owned_quantity': 999})
        with self.assertRaises(UserError):
            row.unlink()
        with self.assertRaises(AccessError):
            model.create({'owned_quantity': 999})

    def test_stock_role_without_fleet_wide_cannot_access_comparison(self):
        user = new_test_user(self.env, login='bunker_stock_restricted', groups='mg_logistics_core.group_logistics_manager,mg_maritime_security.group_vessel_restricted,stock.group_stock_user')
        user.mg_allowed_vessel_ids = [Command.set(self.vessel.ids)]
        with self.assertRaises(AccessError):
            self.env['mg.bunker.stock.comparison'].with_user(user).capture(self.binding.id, self.reading.id, 'Denied')
        with self.assertRaises(AccessError):
            self.binding.with_user(user).read(['location_id'])

    def test_fleet_wide_without_stock_role_cannot_capture(self):
        user = new_test_user(self.env, login='bunker_wide_without_stock', groups='mg_logistics_core.group_logistics_user,mg_maritime_security.group_fleet_wide')
        with self.assertRaises(AccessError):
            self.env['mg.bunker.stock.comparison'].with_user(user).capture(self.binding.id, self.reading.id, 'Denied')

    def test_empty_native_stock_is_zero_and_wizard_is_functional(self):
        wizard = self.env['mg.bunker.comparison.wizard'].with_user(self.operator).create({'binding_id': self.binding.id, 'reading_id': self.reading.id, 'reason': 'Synthetic empty book comparison'})
        action = wizard.action_capture()
        row = self.env['mg.bunker.stock.comparison'].browse(action['res_id'])
        self.assertEqual(row.owned_quantity, 0)
        self.assertEqual(row.consigned_quantity, 0)
        self.assertEqual(row.variance, 32)

    def test_live_mapping_scope_is_revalidated(self):
        outside = self.env['stock.location'].create({'name': 'Outside stores', 'usage': 'internal', 'company_id': self.env.company.id})
        self.location.location_id = outside
        with self.assertRaises(ValidationError):
            self.env['mg.bunker.stock.comparison'].with_user(self.operator).capture(self.binding.id, self.reading.id, 'Invalid moved source')
        with self.assertRaises(UserError):
            self.binding.write({'location_id': outside.id})

    def test_wrong_reading_and_forged_binding_context_are_denied(self):
        other = self.env['mg.bunker.tank'].create({'name': 'Other tank', 'code': 'BS-T2', 'vessel_id': self.vessel.id, 'product_id': self.product.id, 'capacity': 100, 'uom_id': self.product.uom_id.id, 'specification_reference': 'TEST'})
        reading = self.env['mg.bunker.reading'].create({'tank_id': other.id, 'client_reference': str(uuid4()), 'quantity': 1, 'observed_at': fields.Datetime.now()})
        with self.assertRaises(ValidationError):
            self.env['mg.bunker.stock.comparison'].with_user(self.operator).capture(self.binding.id, reading.id, 'Wrong tank')
        with self.assertRaises(AccessError):
            self.env['mg.bunker.stock.binding'].with_user(self.operator).with_context(default_company_id=999).create({'tank_id': other.id, 'location_id': self.location.id})

    def test_mass_conversion_uses_native_uom(self):
        ton = self.env.ref('uom.product_uom_ton')
        location = self.env['stock.location'].create({'name': 'Second synthetic tank', 'usage': 'internal', 'location_id': self.root.id, 'company_id': self.env.company.id})
        tank = self.env['mg.bunker.tank'].create({'name': 'Tonne tank', 'code': 'BS-TON', 'vessel_id': self.vessel.id, 'product_id': self.product.id, 'capacity': 1, 'uom_id': ton.id, 'specification_reference': 'TEST'})
        binding = self.env['mg.bunker.stock.binding'].with_user(self.operator).create({'tank_id': tank.id, 'location_id': location.id})
        reading = self.env['mg.bunker.reading'].create({'tank_id': tank.id, 'client_reference': str(uuid4()), 'quantity': .032, 'observed_at': fields.Datetime.now()})
        self.env['stock.quant']._update_available_quantity(self.product, location, 20)
        model = self.env['mg.bunker.stock.comparison'].with_user(self.operator)
        row = model.browse(model.capture(binding.id, reading.id, 'Unit conversion'))
        self.assertAlmostEqual(row.owned_quantity, .02)
        self.assertAlmostEqual(row.variance, .012)
        self.assertEqual(row.uom_id, ton)

    def test_comparison_context_cannot_forge_quantity_or_clock(self):
        for field in ('owned_quantity', 'company_id', 'compared_at', 'actor_id'):
            with self.assertRaises(AccessError):
                self.env['mg.bunker.stock.comparison'].with_user(self.operator).with_context(**{'default_' + field: 999}).capture(self.binding.id, self.reading.id, 'Denied forged context')

    def test_comparison_and_binding_follow_company_rules(self):
        company = self.env['res.company'].create({'name': 'Synthetic isolated stock company'})
        self.operator.company_ids = [Command.link(company.id)]
        root = self.env['stock.location'].create({'name': 'Other company stores', 'usage': 'internal', 'company_id': company.id})
        location = self.env['stock.location'].create({'name': 'Other company tank', 'usage': 'internal', 'location_id': root.id, 'company_id': company.id})
        kind = self.env['mg.vessel.type'].create({'name': 'Other type', 'company_id': company.id})
        vessel = self.env['mg.vessel'].create({'name': 'Other company vessel', 'code': 'BS-OTHER', 'company_id': company.id, 'vessel_type_id': kind.id, 'stock_location_id': root.id})
        tank = self.env['mg.bunker.tank'].create({'name': 'Other company tank', 'code': 'BS-OTHER', 'vessel_id': vessel.id, 'product_id': self.product.id, 'capacity': 100, 'uom_id': self.product.uom_id.id, 'specification_reference': 'TEST'})
        actor = self.operator.with_company(company)
        binding = self.env['mg.bunker.stock.binding'].with_user(actor).with_company(company).create({'tank_id': tank.id, 'location_id': location.id})
        reading = self.env['mg.bunker.reading'].create({'tank_id': tank.id, 'client_reference': str(uuid4()), 'quantity': 1, 'observed_at': fields.Datetime.now()})
        model = self.env['mg.bunker.stock.comparison'].with_user(actor).with_company(company)
        row = model.browse(model.capture(binding.id, reading.id, 'Other company comparison'))
        wizard = self.env['mg.bunker.comparison.wizard'].with_user(actor).with_company(company).create({'binding_id': binding.id, 'reading_id': reading.id, 'reason': 'Company projection'})
        with self.assertRaises(AccessError):
            wizard.with_context(allowed_company_ids=self.env.company.ids).read(['binding_id'])
        with self.assertRaises(AccessError):
            row.with_context(allowed_company_ids=self.env.company.ids).read(['owned_quantity'])
        with self.assertRaises(AccessError):
            binding.with_user(self.operator).with_context(allowed_company_ids=self.env.company.ids).read(['location_id'])

    def test_comparison_attachments_follow_parent_access(self):
        model = self.env['mg.bunker.stock.comparison'].with_user(self.operator)
        row = model.browse(model.capture(self.binding.id, self.reading.id, 'Attachment scope'))
        attachment = self.env['ir.attachment'].create({'name': 'synthetic-comparison.txt', 'raw': b'synthetic stock evidence', 'res_model': row._name, 'res_id': row.id})
        user = new_test_user(self.env, login='bunker_attachment_restricted', groups='mg_logistics_core.group_logistics_user,stock.group_stock_user')
        with self.assertRaises(AccessError):
            attachment.with_user(user).read(['raw'])

    def test_fleet_wide_without_stock_role_cannot_read_saved_quantities(self):
        model = self.env['mg.bunker.stock.comparison'].with_user(self.operator)
        row = model.browse(model.capture(self.binding.id, self.reading.id, 'Role intersection'))
        user = new_test_user(self.env, login='bunker_stock_no_role_reader', groups='mg_logistics_core.group_logistics_user,mg_maritime_security.group_fleet_wide')
        with self.assertRaises(AccessError):
            row.with_user(user).read(['owned_quantity'])
        with self.assertRaises(AccessError):
            self.binding.with_user(user).read(['location_id'])

    def test_wizard_does_not_bind_hidden_company_sources(self):
        user = new_test_user(self.env, login='bunker_foreign_company_operator', groups='mg_logistics_core.group_logistics_user,mg_maritime_security.group_fleet_wide,stock.group_stock_user')
        company = self.env['res.company'].create({'name': 'Synthetic wizard company'})
        user.write({'company_ids': [Command.set(company.ids)], 'company_id': company.id})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env['mg.bunker.comparison.wizard'].with_user(user).with_company(company).create({'binding_id': self.binding.id, 'reading_id': self.reading.id, 'reason': 'Hidden sources denied before projection'})

    def _period(self):
        opening = self.env['mg.bunker.reading'].with_user(self.operator).create({
            'client_reference': str(uuid4()), 'tank_id': self.tank.id,
            'observed_at': self.reading.observed_at - timedelta(hours=1), 'quantity': 10})
        return self.env['mg.bunker.rob.wizard'].with_user(self.operator).create({
            'binding_id': self.binding.id, 'opening_id': opening.id, 'closing_id': self.reading.id})

    def _movement(self, src, dest, qty, date, inventory=False):
        move = self.env['stock.move'].create({
            'product_id': self.product.id, 'location_id': src.id, 'location_dest_id': dest.id,
            'product_uom_qty': qty, 'product_uom': self.product.uom_id.id,
            'is_inventory': inventory})
        move._action_confirm(merge=False)
        move.quantity = qty
        move.picked = True
        move._action_done()
        move.move_line_ids.date = date
        return move.move_line_ids

    def test_rob_done_lines_boundaries_and_drilldown(self):
        period = self._period()
        supplier = self.env.ref('stock.stock_location_suppliers')
        self._movement(supplier, self.location, 10, period.opening_at)
        receipt = self._movement(supplier, self.location, 20, period.closing_at)
        peer = self.env["stock.location"].create({"name": "Peer tank", "location_id": self.root.id, "usage": "internal", "company_id": self.env.company.id})
        outgoing = self._movement(self.location, peer, 4, period.closing_at)
        incoming = self._movement(peer, self.location, 2, period.closing_at)
        self._movement(supplier, self.location, 5, period.closing_at + timedelta(seconds=1))
        before = self.env['stock.move'].search_count([])
        self.assertEqual((period.receipts, period.inbound, period.outbound), (20, 2, 4))
        self.assertEqual((period.expected, period.variance, period.review_count), (28, 4, 0))
        self.assertEqual(set(period.action_lines()['domain'][0][2]), set((receipt | outgoing | incoming).ids))
        self.assertEqual(self.env['stock.move'].search_count([]), before)

    def test_rob_inventory_and_returns_require_review(self):
        period = self._period()
        self._movement(self.product.property_stock_inventory, self.location, 8, period.closing_at, True)
        self._movement(self.location, self.env.ref('stock.stock_location_suppliers'), 3, period.closing_at)
        self.assertEqual((period.adjustments, period.other, period.review_count), (8, -3, 2))
        self.assertEqual(period.expected, 15)

    def test_rob_invalid_period_and_corrected_source(self):
        period = self._period()
        with self.assertRaises(ValidationError):
            period.write({'opening_id': self.reading.id})
        self.env['mg.bunker.reading'].with_user(self.operator).create({
            'client_reference': str(uuid4()), 'tank_id': self.tank.id,
            'observed_at': self.reading.observed_at, 'quantity': 31,
            'correction_of_id': self.reading.id, 'correction_reason': 'Correction'})
        with self.assertRaises(ValidationError):
            period.action_lines()

    def test_rob_stock_role_required(self):
        period = self._period()
        user = new_test_user(self.env, login='rob_no_stock', groups='mg_logistics_core.group_logistics_user,mg_maritime_security.group_fleet_wide')
        with self.assertRaises(AccessError):
            period.with_user(user).action_lines()
        with self.assertRaises(AccessError):
            period.with_user(user).create({'binding_id': self.binding.id,
                'opening_id': period.opening_id.id, 'closing_id': self.reading.id})

    def _policy_manager(self):
        return new_test_user(self.env, login='fuel_policy_mgr', groups='mg_logistics_core.group_logistics_manager,mg_maritime_security.group_fleet_wide,stock.group_stock_manager')

    def test_consumption_versions_and_suspension(self):
        period = self._period()
        dest = self.env['stock.location'].create({'name': 'Engine', 'usage': 'production', 'company_id': self.env.company.id})
        start = period.closing_at - timedelta(minutes=10)
        self._movement(self.env.ref('stock.stock_location_suppliers'), self.location, 10, period.opening_at)
        for offset, qty in [(-1, 1), (0, 2), (1, 3)]:
            self._movement(self.location, dest, qty, start + timedelta(seconds=offset))
        rules = self.env['mg.bunker.consumption.rule'].with_user(self._policy_manager())
        rule = rules.create({'binding_id': self.binding.id, 'destination_id': dest.id,
                             'effective_at': start, 'reference': 'Test policy'})
        rules.create({'binding_id': self.binding.id, 'effective_at': start + timedelta(seconds=1),
                      'reference': 'Suspend'})
        self.assertEqual((period.consumption, period.other, period.review_count), (2, -4, 2))
        self.assertEqual(period.daily_rate, 48)
        self.assertEqual((period.expected, period.variance), (4, 28))
        with self.assertRaises(ValidationError):
            rule.write({'reference': 'Change'})
        with self.assertRaises(ValidationError):
            rule.unlink()

    def test_consumption_role_and_destination(self):
        vals = {'binding_id': self.binding.id, 'effective_at': self.reading.observed_at,
                'destination_id': self.location.id, 'reference': 'Test'}
        rules = self.env['mg.bunker.consumption.rule']
        with self.assertRaises(AccessError):
            rules.with_user(self.operator).create(vals)
        with self.assertRaises(ValidationError):
            rules.with_user(self._policy_manager()).create(vals)
