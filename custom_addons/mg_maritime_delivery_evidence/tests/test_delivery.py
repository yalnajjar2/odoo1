import base64
from datetime import timedelta

from lxml import etree
from psycopg2 import IntegrityError
from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, tagged
from odoo.addons.mg_general_cargo.tests.common import CargoFixture

MODULE = 'mg_maritime_delivery_evidence'


@tagged('post_install', '-at_install')
class TestMaritimeCustomerReceipt(CargoFixture, TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.approver.write({'group_ids': [Command.link(cls.env.ref(MODULE + '.group_delivery_reviewer').id)]})
        cls.manager.write({'group_ids': [Command.link(cls.env.ref(MODULE + '.group_delivery_reviewer').id)]})

    def _transit(self, enabled=True):
        shipment = self._cargo_shipment()
        if enabled:
            self._as(shipment, self.approver).write({'mg_customer_receipt_required': True})
        leg = self._as(self.env['mg.shipment.leg']).create({
            'shipment_id': shipment.id, 'origin_id': self.origin.id,
            'destination_id': self.destination.id, 'name': 'Synthetic final sea leg', 'mode': 'sea',
        })
        shipment.action_plan()
        shipment.action_start()
        leg.write({'actual_start': fields.Datetime.now() - timedelta(days=1),
                   'actual_end': fields.Datetime.now() - timedelta(minutes=10)})
        return shipment, leg

    def _doc(self, shipment, number, kind='pod', revision=1, attachment=None):
        attachment = attachment or self._as(self.env['ir.attachment']).create({
            'name': 'synthetic-receipt.txt', 'res_model': shipment._name, 'res_id': shipment.id,
            'datas': base64.b64encode(f'Synthetic consignee receipt {number}.'.encode()),
            'company_id': self.company.id,
        })
        return self._as(self.env['mg.shipment.document']).create({
            'shipment_id': shipment.id, 'name': number, 'document_type': kind,
            'attachment_id': attachment.id, 'revision': revision,
        })

    def _receipt(self, shipment, leg, document, quantity, actor=None, **extra):
        return self._as(self.env['mg.maritime.delivery.receipt'], actor).create({
            'shipment_id': shipment.id, 'line_id': shipment.line_ids.id, 'leg_id': leg.id,
            'document_id': document.id, 'receiver_id': self.customer.id,
            'received_at': fields.Datetime.now() - timedelta(minutes=2), 'quantity': quantity,
            **extra,
        })

    def test_01_partial_does_not_close_then_confirmed_balance_does(self):
        shipment, leg = self._transit()
        moves = self.env['account.move'].search_count([])
        pickings = self.env['stock.picking'].search_count([])
        with self.assertRaises(UserError), self.cr.savepoint():
            shipment.action_deliver()
        first = self._receipt(shipment, leg, self._doc(shipment, 'MG-POD-01'), 8)
        with self.assertRaises(UserError), self.cr.savepoint():
            shipment.action_deliver()
        reviewer_receipt = self._as(first, self.approver)
        reviewer_receipt.action_confirm()
        self.assertTrue(reviewer_receipt.action_confirm())
        with self.assertRaises(UserError), self.cr.savepoint():
            shipment.action_deliver()
        excessive = self._receipt(shipment, leg, self._doc(shipment, 'MG-POD-02'), 13)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._as(excessive, self.approver).action_confirm()
        third = self._receipt(shipment, leg, self._doc(shipment, 'MG-POD-03'), 12)
        self._as(third, self.approver).action_confirm()
        shipment.action_deliver()
        self.assertEqual(shipment.state, 'delivered')
        self.assertEqual(self.env['account.move'].search_count([]), moves)
        self.assertEqual(self.env['stock.picking'].search_count([]), pickings)

    def test_02_wrong_documents_duplicates_and_self_review(self):
        shipment, leg = self._transit()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._receipt(shipment, leg, self._doc(shipment, 'DISCHARGE', 'delivery'), 10)
        receipt = self._receipt(shipment, leg, self._doc(shipment, 'MG-POD-07'), 10, self.approver)
        with self.assertRaises(AccessError):
            receipt.action_confirm()
        with self.assertRaises(AccessError):
            self._as(receipt).action_confirm()
        with self.assertRaises(AccessError):
            self._as(receipt, self.manager).write({'state': 'confirmed'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._receipt(shipment, leg, self._doc(shipment, 'CTX'), 10, state='confirmed')
        repeated = self._doc(shipment, 'mg-pod-07', revision=2)
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self._receipt(shipment, leg, repeated, 10)
        replay = self._doc(shipment, 'OTHER-REF', attachment=receipt.document_id.attachment_id)
        with self.assertRaises(IntegrityError), self.cr.savepoint():
            self._receipt(shipment, leg, replay, 10)
        self._as(receipt, self.manager).action_void()
        with self.assertRaises(UserError), self.cr.savepoint():
            shipment.action_deliver()
        self.assertEqual(receipt.state, 'void')

    def test_03_cross_company_and_default_policy(self):
        legacy, _ = self._transit(enabled=False)
        self.assertFalse(legacy.mg_customer_receipt_required)
        self.assertTrue(legacy.action_deliver())
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._cargo_shipment(mg_customer_receipt_required=True)
        voyage, leg = self._transit()
        record = self._receipt(voyage, leg, self._doc(voyage, 'VISIBLE'), 10)
        outsider = self.env['res.users'].with_context(no_reset_password=True).create({
            'name': 'Synthetic other company',
            'login': 'mg_delivery_foreign_test',
            'company_id': self.foreign_company.id,
            'company_ids': [Command.set(self.foreign_company.ids)],
            'group_ids': [Command.link(self.env.ref(MODULE + '.group_delivery_reviewer').id)],
        })
        foreign = record.with_user(outsider).with_context(allowed_company_ids=self.foreign_company.ids)
        self.assertFalse(foreign.search([('id', '=', record.id)]))
        with self.assertRaises(AccessError):
            foreign.action_confirm()
        with self.assertRaises(UserError), self.cr.savepoint():
            self._as(voyage, self.approver).write({'mg_customer_receipt_required': False})

    def test_04_both_language_views(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_' + MODULE)._update_translations(filter_lang='ar_001')
        for view in ('mg_shipment.view_shipment_form', 'mg_general_cargo.cargo_shipment_form'):
            form = self._as(self.env['mg.shipment'], self.approver)
            ar = form.with_context(lang='ar_001').get_view(self.env.ref(view).id, 'form')['arch']
            en = form.with_context(lang='en_US').get_view(self.env.ref(view).id, 'form')['arch']
            self.assertIn('إثبات استلام العميل', ar)
            self.assertIn('Customer receipt', en)
            self.assertEqual(len(etree.fromstring(en).xpath("//page[@name='mg_customer_receipt']")), 1)
            self.assertIn('التفريغ في الميناء والتسليم للعميل والإقفال المالي مراحل منفصلة', ar)
            self.assertIn('يمكن تسجيل الاستلام الجزئي', ar)
            self.assertIn('independently confirmed receipts must cover every cargo line', en)
        ref = self.env.ref(MODULE + '.receipt_form')
        for lang, proof, review in (
            ('ar_001', 'الشحنة ومحضر الاستلام الموقّع', 'سجل المراجعة المستقلة'),
            ('en_US', 'Shipment and signed evidence', 'Independent review record'),
        ):
            receipt = self._as(self.env['mg.maritime.delivery.receipt'], self.approver).with_context(lang=lang)
            arch = receipt.get_view(ref.id, 'form')['arch']
            self.assertIn(proof, arch)
            self.assertIn(review, arch)
            self.assertIn('name="action_confirm"', arch)


    def test_05_single_voyage_loading_discharge_and_consignee_delivery(self):
        shipment = self._cargo_shipment()
        self._as(shipment, self.approver).write({'mg_customer_receipt_required': True})
        shipment_leg = self._as(self.env['mg.shipment.leg']).create({
            'shipment_id': shipment.id, 'origin_id': self.origin.id,
            'destination_id': self.destination.id, 'name': 'Synthetic owned-vessel journey', 'mode': 'sea',
        })
        shipment.action_plan()
        voyage = self._cargo_voyage(shipment=shipment)
        load = self._port_call(voyage, sequence=10)
        unload = self._port_call(
            voyage, sequence=20, port_id=self.destination.id,
            planned_start=voyage.planned_end - timedelta(hours=2),
            planned_end=voyage.planned_end - timedelta(hours=1))
        self._start(voyage)
        shipment.action_start()
        shipment_leg.actual_start = voyage.actual_start
        load.action_arrive()
        self._tally(voyage.cargo_ids, port_call_id=load.id, weight_tonnes=100, package_count=20).action_file()
        load.action_depart()
        voyage.leg_ids.action_start()
        voyage.leg_ids.action_complete()
        unload.action_arrive()
        self._tally(voyage.cargo_ids, port_call_id=unload.id, event_type='discharging',
                    weight_tonnes=100, package_count=20).action_file()
        unload.action_depart()
        voyage.action_complete()
        shipment_leg.actual_end = voyage.actual_end
        self.assertEqual(voyage.cargo_ids.shipment_id, shipment)
        self.assertEqual(voyage.cargo_ids.discharged_weight_tonnes, 100)
        self.assertEqual(shipment.state, 'in_transit')
        with self.assertRaises(UserError), self.cr.savepoint():
            shipment.action_deliver()
        receipt = self._receipt(shipment, shipment_leg, self._doc(shipment, 'VOYAGE-POD-01'), 20,
                                received_at=fields.Datetime.now())
        self._as(receipt, self.approver).action_confirm()
        self.assertTrue(shipment.action_deliver())
        self.assertEqual(shipment.state, 'delivered')
        self.assertEqual(voyage.state, 'completed')

    def test_06_contractual_delivery_quotas_are_independent_and_bounded(self):
        shipment, final_leg = self._transit()
        line = shipment.line_ids
        first = self._voyage(with_cargo=False)
        second = self._voyage(with_cargo=False, vessel_id=self.vessel_b.id)
        a = self._allocation(first, shipment=shipment, weight_tonnes=60, volume_m3=72,
                             planned_package_count=12)
        b = self._allocation(second, shipment=shipment, weight_tonnes=40, volume_m3=48,
                             planned_package_count=8)
        first.action_plan()
        second.action_plan()
        quotas = self._as(self.env['mg.maritime.delivery.quota'])

        def draft(cargo, quantity, **extra):
            return quotas.create({
                'cargo_id': cargo.id, 'shipment_id': shipment.id, 'line_id': line.id,
                'uom_id': line.uom_id.id, 'quantity': quantity,
                'contract_reference': 'SYNTH-CONTRACT-001',
                'responsibility_clause': 'Section 4: final customer delivery duty',
                **extra,
            })

        with self.assertRaises(AccessError), self.cr.savepoint():
            draft(a, 12, state='approved')
        first_quota = draft(a, 12)
        with self.assertRaises(AccessError), self.cr.savepoint():
            first_quota.action_approve()
        self.assertTrue(self._as(first_quota, self.approver).action_approve())
        self.assertTrue(self._as(first_quota, self.approver).action_approve())
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._as(first_quota, self.approver).write({'quantity': 13})
        wrong_quota = draft(b, 9)
        with self.assertRaisesRegex(ValidationError, 'cannot exceed'), self.cr.savepoint():
            self._as(wrong_quota, self.approver).action_approve()
        self.assertEqual(wrong_quota.state, 'draft')
        second_quota = draft(b, 8)
        self.assertTrue(self._as(second_quota, self.approver).action_approve())
        self.assertEqual(first_quota.approved_line_quantity, 20)
        self.assertEqual(second_quota.approved_rounding, line.uom_id.rounding)
        self.assertEqual(shipment.state, 'in_transit')
        self.assertFalse(self.env['mg.maritime.delivery.receipt'].search_count([
            ('shipment_id', '=', shipment.id)]))
        moves = self.env['account.move'].search_count([])
        pod_a = self._receipt(shipment, final_leg, self._doc(shipment, 'ATTR-FIRST'), 14)
        pod_b = self._receipt(shipment, final_leg, self._doc(shipment, 'ATTR-SECOND'), 6)
        for receipt in pod_a | pod_b:
            self._as(receipt, self.approver).action_confirm()

        def attribution(quota, receipt, quantity):
            return self._as(self.env['mg.maritime.delivery.attribution']).create({
                'quota_id': quota.id, 'receipt_id': receipt.id, 'quantity': quantity,
            })

        other, other_leg = self._transit()
        wrong = self._receipt(other, other_leg, self._doc(other, 'ATTR-OTHER'), 2)
        with self.assertRaisesRegex(ValidationError, 'share the shipment'), self.cr.savepoint():
            attribution(first_quota, wrong, 2)
        separation = attribution(first_quota, pod_a, 12)
        with self.assertRaises(AccessError), self.cr.savepoint():
            self._as(separation, self.approver).action_approve()
        approved_a = self._as(separation, self.manager)
        self.assertTrue(approved_a.action_approve())
        self.assertTrue(approved_a.action_approve())
        self.assertEqual(approved_a.snapshot['voyage_id'], first.id)
        self.assertEqual(approved_a.snapshot['receipt_leg_id'], final_leg.id)
        self.assertEqual(approved_a.snapshot['quantity'], 12)
        with self.assertRaisesRegex(ValidationError, 'already has an active'), self.cr.savepoint():
            self._as(attribution(first_quota, pod_a, 1), self.manager).action_approve()
        with self.assertRaisesRegex(ValidationError, 'exceeds'), self.cr.savepoint():
            self._as(attribution(second_quota, pod_a, 3), self.manager).action_approve()
        with self.assertRaisesRegex(ValidationError, 'exceeds'), self.cr.savepoint():
            self._as(attribution(first_quota, pod_b, 1), self.manager).action_approve()
        self.assertTrue(self._as(attribution(second_quota, pod_a, 2), self.manager).action_approve())
        self.assertTrue(shipment.action_deliver())
        b_part = self._as(attribution(second_quota, pod_b, 6), self.manager)
        self.assertTrue(b_part.action_approve())
        snapshot = b_part.snapshot
        with self.assertRaises(UserError), self.cr.savepoint():
            b_part.action_void('Correction must be independent')
        self.assertTrue(self._as(b_part, self.approver).action_void('Duplicate allocation reconciliation'))
        self.assertEqual(b_part.state, 'void')
        self.assertEqual(b_part.snapshot, snapshot)
        self.assertEqual(pod_b.state, 'confirmed')
        self.assertTrue(self._as(attribution(second_quota, pod_b, 6), self.manager).action_approve())
        self.assertEqual(shipment.state, 'delivered')
        self.assertEqual(self.env['account.move'].search_count([]), moves)
        self.approver.write({
            'group_ids': [Command.link(self.env.ref('mg_maritime_security.group_vessel_restricted').id)],
            'mg_allowed_vessel_ids': [Command.set(self.vessel.ids)],
            'company_ids': [Command.link(self.foreign_company.id)],
        })
        review_model = self._as(self.env[quotas._name], self.approver)
        self.assertFalse(review_model.env.user.has_group('mg_maritime_security.group_fleet_wide'))
        ids = (first_quota | second_quota).ids
        self.assertEqual(review_model.search([('id', 'in', ids)]).ids, first_quota.ids)
        with self.assertRaises(AccessError), self.cr.savepoint():
            review_model.browse(second_quota.id).action_approve()
        foreign = review_model.with_context(allowed_company_ids=self.foreign_company.ids)
        self.assertFalse(foreign.search([('id', 'in', ids)]))
        with self.assertRaises(AccessError), self.cr.savepoint():
            foreign.browse(first_quota.id).action_approve()
