from datetime import timedelta

from lxml import etree
from psycopg2.errors import UniqueViolation
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import tagged
from odoo.tests.common import TransactionCase, new_test_user


@tagged('post_install', '-at_install')
class TestTripOperations(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.manager = new_test_user(e, login='road_evidence_manager',
            groups='mg_land_transport.group_transport_manager,account.group_account_readonly')
        cls.dispatcher = new_test_user(e, login='road_evidence_dispatcher',
            groups='mg_land_transport.group_transport_user')
        cls.approver = new_test_user(e, login='road_evidence_approver',
            groups='mg_land_transport.group_transport_manager')
        cls.origin, cls.destination = e['mg.location'].create([
            {'name': name, 'code': name, 'country_id': e.ref('base.ye').id, 'kind': 'warehouse'}
            for name in ('Road Test Depot A', 'Road Test Depot B')
        ])
        cls.category = e['mg.driver.license.category'].create({'name': 'Heavy vehicles', 'code': 'ROAD-H'})
        cls.route = e['mg.transport.route'].create({
            'name': 'Road test route', 'origin_id': cls.origin.id, 'destination_id': cls.destination.id,
            'required_license_category_id': cls.category.id,
        })
        cls.driver = e['mg.transport.driver'].create({
            'partner_id': e['res.partner'].create({'name': 'Road test driver'}).id,
            'license_number': 'ROAD-DRIVER', 'license_expiry': fields.Date.today() + timedelta(days=90),
            'available': True, 'license_category_ids': [Command.link(cls.category.id)],
        })
        brand = e['fleet.vehicle.model.brand'].create({'name': 'Road test brand'})
        model = e['fleet.vehicle.model'].create({'name': 'Road test tractor', 'brand_id': brand.id})
        cls.tractor = e['fleet.vehicle'].create({
            'model_id': model.id, 'company_id': e.company.id, 'mg_readiness': 'ready',
            'mg_max_weight_kg': 1000, 'mg_max_volume_m3': 50,
            'mg_permit_expiry': fields.Date.today() + timedelta(days=90),
        })
        e['mg.approval.policy'].create({
            'name': 'Road evidence test approval', 'company_id': e.company.id,
            'model_id': e['ir.model']._get_id('mg.transport.order'),
            'minimum_amount': 0, 'approver_ids': [Command.link(cls.approver.id)], 'quorum': 1,
        })
        order = e['mg.transport.order'].with_user(cls.manager).create({
            'partner_id': e['res.partner'].create({'name': 'Road test customer'}).id,
            'route_id': cls.route.id, 'amount': 100,
            'line_ids': [Command.create({'name': 'Road test cargo', 'quantity': 1,
                'uom_id': e.ref('uom.product_uom_unit').id, 'unit_weight_kg': 2, 'unit_volume_m3': 1})],
        })
        order.action_submit()
        order.with_user(cls.approver).action_approve()
        depart = fields.Datetime.now() + timedelta(days=1)
        cls.trip = e['mg.transport.trip'].with_user(cls.manager).create({
            'route_id': cls.route.id, 'vehicle_id': cls.tractor.id, 'driver_id': cls.driver.id,
            'planned_start': depart, 'planned_end': depart + timedelta(hours=8),
            'load_ids': [Command.create({'order_line_id': order.line_ids.id, 'quantity': 1})],
            'stop_ids': [Command.create({'kind': 'load', 'location_id': cls.origin.id}),
                         Command.create({'kind': 'unload', 'location_id': cls.destination.id})],
        })
        cls.trip.action_assign()
        cls.trip.action_start()
        cls.checkpoint = e['mg.trip.checkpoint'].with_user(cls.dispatcher)
        cls.fuel = e['mg.trip.fuel.log'].with_user(cls.dispatcher)
        cls.expenses = e['mg.trip.expense.evidence'].with_user(cls.manager)

    def test_manual_history_latest_report_and_duplicate(self):
        now = fields.Datetime.now()
        first = self.checkpoint.create({'trip_id': self.trip.id, 'location_id': self.origin.id,
                                        'reference': 'cp-1', 'observed_at': now - timedelta(minutes=2)})
        recent = self.checkpoint.create({'trip_id': self.trip.id, 'location_label': 'Gate 2',
                                        'reference': 'cp-2', 'observed_at': now})
        self.checkpoint.create({'trip_id': self.trip.id, 'location_label': 'Earlier update',
                                'reference': 'cp-3', 'observed_at': now - timedelta(minutes=4)})
        self.assertEqual(self.trip.last_checkpoint_id, recent)
        self.assertEqual(self.trip.last_checkpoint_location, 'Gate 2')
        self.assertEqual(first.vehicle_id, self.tractor)
        with self.assertRaises(UniqueViolation):
            self.checkpoint.create({'trip_id': self.trip.id, 'location_label': 'Duplicate', 'reference': ' CP-1 '})
        with self.assertRaises(UserError):
            recent.with_user(self.manager).write({'location_label': 'Edited'})

    def test_fuel_and_driver_evidence_do_not_post(self):
        before = self.env['account.move'].search_count([])
        odo = self.tractor.odometer
        log = self.fuel.create({'trip_id': self.trip.id, 'station_name': 'Synthetic fuel station',
                                'volume_liters': 45, 'odometer_km': 51234, 'reference': 'fuel-1'})
        self.assertEqual(log.driver_id, self.driver)
        for kind, ref in (('fuel', 'invoice-1'), ('advance', 'voucher-2'), ('allowance', 'voucher-3')):
            self.expenses.create({'trip_id': self.trip.id, 'expense_type': kind,
                'amount': 35, 'reference': ref, 'evidence_note': 'إيصال اختباري'})
        self.assertEqual(set(self.trip.expense_evidence_ids.mapped('expense_type')), {'fuel', 'advance', 'allowance'})
        self.assertEqual(self.env['account.move'].search_count([]), before)
        self.assertEqual(self.tractor.odometer, odo)

    def test_validation_roles_and_company_boundary(self):
        with self.assertRaises(ValidationError):
            self.fuel.create({'trip_id': self.trip.id, 'station_name': 'Station',
                              'volume_liters': -10, 'odometer_km': 2, 'reference': 'neg'})
        with self.assertRaises(ValidationError):
            self.checkpoint.create({'trip_id': self.trip.id, 'location_label': 'Future',
                'observed_at': fields.Datetime.now() + timedelta(days=1), 'reference': 'future'})
        with self.assertRaises(ValidationError):
            self.checkpoint.with_context(default_vehicle_id=self.tractor.id).create(
                {'trip_id': self.trip.id, 'location_label': 'Forged default', 'reference': 'tamper'})
        data = {'trip_id': self.trip.id, 'expense_type': 'advance', 'amount': 35,
                'reference': 'voucher', 'evidence_note': 'Mock receipt'}
        with self.assertRaises(AccessError):
            self.expenses.with_user(self.dispatcher).create(data)
        expense = self.expenses.create(data)
        with self.assertRaises(AccessError):
            expense.with_user(self.dispatcher).read(['amount'])
        other = self.env['res.company'].create({'name': 'Road security external company'})
        foreign = new_test_user(self.env, login='foreign_road_ops', company_id=other.id,
            company_ids=[Command.set(other.ids)], groups='mg_land_transport.group_transport_user')
        event = self.checkpoint.create({'trip_id': self.trip.id, 'location_label': 'Gate', 'reference': 'loc'})
        with self.assertRaises(AccessError):
            event.with_user(foreign).read(['location_label'])
        with self.assertRaises(AccessError):
            self.checkpoint.with_user(foreign).create(
                {'trip_id': self.trip.id, 'location_label': 'Other company', 'reference': 'blocked'})

    def test_trip_form_tabs_and_role_visibility(self):
        form = self.env.ref('mg_land_transport.transport_trip_form')
        for user, finance_visible in ((self.manager, True), (self.dispatcher, False)):
            arch = etree.fromstring(self.trip.with_user(user).get_view(form.id, 'form')['arch'].encode())
            self.assertTrue(arch.xpath("//field[@name='checkpoint_ids']"))
            self.assertTrue(arch.xpath("//field[@name='fuel_log_ids']"))
            self.assertEqual(bool(arch.xpath("//field[@name='expense_evidence_ids']")), finance_visible)
