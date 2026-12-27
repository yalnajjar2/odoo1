from odoo import Command
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged, new_test_user


@tagged('post_install', '-at_install')
class TestMarineEquipment(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        kind = cls.env['mg.vessel.type'].create({'name': 'PMS test'})
        cls.a, cls.b = cls.env['mg.vessel'].create([
            {'name': code, 'code': code, 'vessel_type_id': kind.id} for code in ('PMS-A', 'PMS-B')])
        cls.assets = cls.env['maintenance.equipment']
        cls.engine = cls.assets.create({'name': 'Engine', 'mg_vessel_id': cls.a.id})
        cls.pump = cls.assets.create({'name': 'Pump', 'mg_vessel_id': cls.a.id,
                                      'mg_parent_equipment_id': cls.engine.id})

    def test_hierarchy(self):
        self.assertEqual(self.engine.mg_component_ids, self.pump)
        with self.assertRaises(ValidationError):
            self.engine.write({'mg_parent_equipment_id': self.pump.id})
        self.pump.active = False
        with self.assertRaises(ValidationError):
            self.engine.write({'mg_vessel_id': self.b.id})

    def test_cross_ship(self):
        with self.assertRaises(ValidationError):
            self.pump.write({'mg_vessel_id': self.b.id})
        with self.assertRaises(ValidationError):
            self.assets.create({'name': 'Office', 'mg_parent_equipment_id': self.engine.id})
        self.assertFalse(self.assets.create({'name': 'Office'}).mg_vessel_id)

    def test_excluded_parent(self):
        user = new_test_user(self.env, login='marine_pms_test',
            groups='mg_maritime_security.group_vessel_restricted,mg_logistics_core.group_logistics_manager,maintenance.group_equipment_manager',
            mg_allowed_vessel_ids=[Command.set(self.b.ids)])
        with self.assertRaises(AccessError):
            self.assets.with_user(user).create({'name': 'Hidden', 'mg_vessel_id': self.b.id,
                                                'mg_parent_equipment_id': self.engine.id})

    def _reviewer(self, login='pms_review'):
        return new_test_user(self.env, login=login, groups='maintenance.group_equipment_manager,mg_logistics_core.group_logistics_manager,mg_maritime_security.group_fleet_wide')

    def _prepare(self, row):
        row.write({'mg_work': 'Service', 'mg_inspection': 'Checked', 'mg_materials': 'No parts', 'mg_no_parts': True})

    def _scheduled(self):
        return self.env['maintenance.request'].create({
            'name': 'Pump service', 'equipment_id': self.pump.id,
            'maintenance_type': 'preventive', 'recurring_maintenance': True,
            'repeat_interval': 2, 'repeat_unit': 'week', 'repeat_type': 'forever',
            'schedule_date': '2030-01-01 10:00:00'})

    def test_repeat_close_and_next_cycle(self):
        from datetime import timedelta
        request = self._scheduled()
        done = self.env['maintenance.stage'].create({'name': 'Completed', 'done': True, 'sequence': 900})
        reviewer = self._reviewer()
        self._prepare(request)
        request = request.with_user(reviewer)
        original = request.stage_id
        request.stage_id = done
        child = request.mg_next_ids
        self.assertEqual(child.schedule_date, request.schedule_date + timedelta(days=14))
        self.assertEqual(child.mg_previous_id, request)
        request.stage_id = done
        request.stage_id = original
        self._prepare(request.with_env(self.env))
        request.stage_id = done
        self.assertEqual(self.env['maintenance.request'].search_count([('equipment_id', '=', self.pump.id)]), 2)
        self._prepare(child.with_env(self.env))
        with self.assertRaises(AccessError):
            child.stage_id = done
        child.with_user(self._reviewer('pms_second')).stage_id = done
        self.assertEqual(child.mg_next_ids.schedule_date, child.schedule_date + timedelta(days=14))
        with self.assertRaises(ValidationError):
            child.equipment_id = self.engine
        with self.assertRaises(ValidationError):
            child.mg_next_ids.unlink()

    def test_end_date_and_manual_links(self):
        request = self._scheduled()
        request.write({'repeat_type': 'until', 'repeat_until': '2030-01-10'})
        done = self.env['maintenance.stage'].create({'name': 'Completed', 'done': True, 'sequence': 900})
        self._prepare(request)
        request.with_user(self._reviewer()).stage_id = done
        self.assertFalse(request.mg_next_ids)
        with self.assertRaises(AccessError):
            request.write({'mg_previous_id': request.id})
        with self.assertRaises(AccessError):
            request.with_context(default_mg_previous_id=request.id).create({'name': 'Invalid'})

    def test_missing_schedule_and_atomic_close(self):
        request = self._scheduled()
        done = self.env['maintenance.stage'].create({'name': 'Completed', 'done': True, 'sequence': 900})
        self._prepare(request)
        request = request.with_user(self._reviewer())
        with self.assertRaises(ValidationError):
            request.write({'stage_id': done.id, 'repeat_interval': 3})
        request.schedule_date = False
        with self.assertRaises(ValidationError):
            request.stage_id = done
        self.assertFalse(request.mg_next_ids)

    def test_meter_due_retry_and_next_target(self):
        self.pump.write({'mg_hours': 99, 'mg_target_hours': 100})
        with self.assertRaises(ValidationError):
            self.pump.action_mg_evaluate()
        self.pump.mg_hours = 100
        first = self.pump.action_mg_evaluate()
        self.assertEqual(first, self.pump.action_mg_evaluate())
        request = self.env['maintenance.request'].search(first['domain'])
        self.assertEqual(request.mg_trigger_hours, 100)
        request.archive = True
        self.assertEqual(first, self.pump.action_mg_evaluate())
        self.pump.write({'mg_hours': 205, 'mg_target_hours': 200})
        self.assertNotEqual(first, self.pump.action_mg_evaluate())
        with self.assertRaises(ValidationError):
            self.pump.mg_hours = 90

    def test_condition_independent_and_protected(self):
        self.engine.write({'mg_hours': 10, 'mg_target_hours': 10, 'mg_condition_ref': ' VIB-1 '})
        action = self.engine.action_mg_evaluate()
        self.engine.mg_condition_ref = 'vib-1'
        self.assertEqual(action, self.engine.action_mg_evaluate())
        rows = self.env['maintenance.request'].search(action['domain'])
        self.assertEqual(len(rows), 2)
        with self.assertRaises(AccessError):
            rows.write({'mg_trigger_key': False})
        with self.assertRaises(ValidationError):
            rows.unlink()
        with self.assertRaises(ValidationError):
            rows.write({'equipment_id': self.pump.id})
        with self.assertRaises(AccessError):
            rows.with_context(default_mg_trigger_key='fake').create({'name': 'Fake'})

    def test_completion_controls(self):
        request = self._scheduled()
        reviewer = self._reviewer()
        done = self.env['maintenance.stage'].create({'name': 'Completed', 'done': True, 'sequence': 900})
        with self.assertRaises(ValidationError):
            request.with_user(reviewer).stage_id = done
        with self.assertRaises(AccessError):
            request.write({'mg_approved_by': reviewer.id})
        self._prepare(request)
        with self.assertRaises(AccessError):
            request.stage_id = done
        request.with_user(reviewer).stage_id = done
        self.assertEqual(request.mg_approved_by, reviewer)
        self.assertFalse(request.mg_next_ids.mg_work)
        with self.assertRaises(ValidationError):
            request.mg_work = 'Changed'

    def test_no_indirect_completion(self):
        request = self._scheduled()
        done = self.env['maintenance.stage'].create({'name': 'Completed', 'done': True, 'sequence': 900})
        with self.assertRaises(ValidationError):
            request.stage_id.done = True
        with self.assertRaises(ValidationError):
            request.equipment_id = False
        with self.assertRaises(ValidationError):
            self.env['maintenance.request'].with_context(default_stage_id=done.id).create({
                'name': 'Invalid', 'equipment_id': self.engine.id})
        with self.assertRaises(ValidationError):
            self.pump.mg_vessel_id = False

    def _issue(self):
        root = self.env['stock.location'].create({'name': 'Vessel stores', 'usage': 'internal',
                                                  'company_id': self.env.company.id})
        self.a.stock_location_id = root
        target = self.env['stock.location'].create({'name': 'Workshop', 'usage': 'production',
                                                    'company_id': self.env.company.id})
        part = self.env['product.product'].create({'name': 'Seal', 'is_storable': True})
        self.env['stock.quant']._update_available_quantity(part, root, 4)
        picking = self.env['stock.picking'].create({
            'picking_type_id': self.env['stock.warehouse'].search([
                ('company_id', '=', self.env.company.id)], limit=1).int_type_id.id,
            'location_id': root.id, 'location_dest_id': target.id,
            'move_ids': [Command.create({'product_id': part.id, 'product_uom_qty': 2,
                'product_uom': part.uom_id.id, 'location_id': root.id, 'location_dest_id': target.id})]})
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked = True
        picking._action_done()
        return picking

    def test_issue_scope_and_close(self):
        issue = self._issue()
        request = self._scheduled()
        request.write({'mg_issue_id': issue.id, 'mg_work': 'Replaced seals',
                       'mg_inspection': 'Tested', 'mg_materials': 'Two seals'})
        reviewer = self._reviewer()
        done = self.env['maintenance.stage'].create({'name': 'Finished', 'done': True, 'sequence': 900})
        with self.assertRaises(AccessError):
            request.with_user(reviewer).stage_id = done
        reviewer.group_ids = [Command.link(self.env.ref('stock.group_stock_user').id)]
        root = self.a.stock_location_id
        self.a.stock_location_id = False
        with self.assertRaises(ValidationError):
            request.with_user(reviewer).stage_id = done
        self.a.stock_location_id = root
        request.with_user(reviewer).stage_id = done
        self.assertFalse(request.mg_next_ids.mg_issue_id)
        self.assertEqual(issue.move_line_ids.quantity, 2)

    def test_issue_disclosure_required(self):
        request = self._scheduled()
        self._prepare(request)
        request.mg_no_parts = False
        reviewer = self._reviewer()
        done = self.env['maintenance.stage'].create({'name': 'Finished', 'done': True, 'sequence': 900})
        with self.assertRaises(ValidationError):
            request.with_user(reviewer).stage_id = done
        issue = self._issue()
        with self.assertRaises(ValidationError):
            request.write({'mg_no_parts': True, 'mg_issue_id': issue.id})

    def test_dedicated_issue_only(self):
        from psycopg2.errors import UniqueViolation
        issue = self._issue()
        first, second = self._scheduled(), self._scheduled()
        first.mg_issue_id = issue
        self.env.flush_all()
        with self.assertRaises(UniqueViolation), self.env.cr.savepoint():
            second.mg_issue_id = issue
            self.env.flush_all()
        self.assertEqual(first.mg_issue_id, issue)
        self.assertFalse(second.mg_issue_id)

    def _material_return(self, issue, quantity, complete=True):
        wizard = self.env['stock.return.picking'].create({'picking_id': issue.id})
        wizard.product_return_moves.quantity = quantity
        picking = wizard._create_return()
        if complete:
            picking.move_ids.quantity = quantity
            picking.move_ids.picked = True
            picking._action_done()
        return picking

    def test_material_balance_from_actual_native_movements(self):
        issue = self._issue()
        request = self._scheduled()
        request.mg_issue_id = issue
        self.assertIn('2.00 issued, 0.00 returned, 2.00 net', request.with_context(lang="en_US").mg_material_balance)
        pending = self._material_return(issue, 1, complete=False)
        self.assertIn('2.00 issued, 0.00 returned', request.with_context(lang="en_US").mg_material_balance)
        pending.action_cancel()
        first = self._material_return(issue, 1)
        self.assertIn('2.00 issued, 1.00 returned, 1.00 net', request.with_context(lang="en_US").mg_material_balance)
        self._material_return(issue, 1)
        self.assertIn('2.00 issued, 2.00 returned, 0.00 net', request.with_context(lang="en_US").mg_material_balance)
        self.assertEqual(issue.move_line_ids.quantity, 2)
        self.assertEqual(first.move_ids.origin_returned_move_id, issue.move_ids)
        self.assertFalse(request.done)
        manager = self._reviewer('pms_material_no_stock')
        self.assertNotIn('mg_material_balance', request.with_user(manager).fields_get())
        with self.assertRaises(AccessError):
            request.with_user(manager).read(['mg_material_balance'])

    def test_material_returns_requiring_review_have_no_net(self):
        issue = self._issue()
        request = self._scheduled()
        request.mg_issue_id = issue
        first = self._material_return(issue, 1)
        self._material_return(first, 1)
        self.assertIn('No net quantity is shown', request.with_context(lang="en_US").mg_material_balance)

    def test_over_return_has_no_net(self):
        issue = self._issue()
        next_request = self._scheduled()
        next_request.mg_issue_id = issue
        self._material_return(issue, 3)
        self.assertIn('No net quantity is shown', next_request.with_context(lang="en_US").mg_material_balance)

    def test_material_balance_not_partial_under_stock_rules(self):
        issue = self._issue()
        request = self._scheduled()
        request.mg_issue_id = issue
        self._material_return(issue, 1)
        returned = self._material_return(issue, 1)
        reviewer = self._reviewer('pms_material_limited_stock')
        reviewer.group_ids = [Command.link(self.env.ref('stock.group_stock_user').id)]
        self.env['ir.rule'].create({
            'name': 'Test inaccessible return detail',
            'model_id': self.env['ir.model']._get_id('stock.move.line'),
            'domain_force': str([('id', 'not in', returned.move_line_ids.ids)]),
        })
        info = request.with_user(reviewer).with_context(lang="en_US").mg_material_balance
        self.assertIn('not available with these stock permissions', info)
        self.assertNotIn('Seal', info)

    def test_material_balance_arabic_in_native_form(self):
        issue = self._issue()
        request = self._scheduled()
        request.mg_issue_id = issue
        self.env['res.lang']._activate_lang('ar_001')
        module = self.env['ir.module.module'].search([('name', '=', 'mg_marine_pms')])
        module._update_translations(filter_lang='ar_001')
        ar = request.with_context(lang='ar_001')
        self.assertEqual(ar.fields_get(['mg_material_balance'])['mg_material_balance']['string'],
                         'مطابقة صرف ومرتجع قطع الغيار')
        self.assertIn('المصروف', ar.mg_material_balance)
        self.assertIn('mg_material_balance', ar.get_view(
            self.env.ref('maintenance.hr_equipment_request_view_form').id, 'form')['arch'])

    def test_bilingual_native_equipment_and_completion_forms(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_marine_pms')])._update_translations(
            filter_lang='ar_001',
        )
        viewer = self._reviewer("pms_bilingual_view")
        for model, ref, en, ar in (
            ('maintenance.equipment', 'maintenance.hr_equipment_view_form',
             ('Maintenance triggers', 'Open or create due maintenance requests', 'Equipment hierarchy'),
             ('أسباب استحقاق الصيانة', 'فتح أو إنشاء طلبات الصيانة المستحقة', 'تسلسل المعدات ومكوّناتها')),
            ('maintenance.request', 'maintenance.hr_equipment_request_view_form',
             ('Completion review trail', 'does not clear the vessel', 'Linked maintenance cycles'),
             ('سجل مراجعة واعتماد الإنجاز', 'لا يُعد تصريحًا بمغادرة السفينة', 'دورات الصيانة المرتبطة')),
        ):
            for lang, terms in (('en_US', en), ('ar_001', ar)):
                arch = self.env[model].with_user(viewer).with_context(lang=lang).get_view(self.env.ref(ref).id, 'form')['arch']
                for term in terms:
                    self.assertIn(term, arch)
