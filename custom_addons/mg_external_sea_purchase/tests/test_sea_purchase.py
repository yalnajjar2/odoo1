from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestExternalSeaPurchase(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.buyer = new_test_user(e, login='marine_service_buyer', groups=(
            'mg_logistics_core.group_logistics_user,purchase.group_purchase_user'))
        cls.awarder = new_test_user(e, login='marine_service_awarder', groups=(
            'mg_logistics_core.group_logistics_manager,purchase.group_purchase_manager'))
        cls.purchase_only = new_test_user(e, login='marine_no_logistics', groups='purchase.group_purchase_manager')
        cls.vendor, cls.alt = e['res.partner'].create([
            {'name': 'Synthetic sea vendor'}, {'name': 'Synthetic alternative vendor'},
        ])
        cls.service = e['product.product'].create({'name': 'Synthetic sea freight', 'type': 'service'})
        cls.goods = e['product.product'].create({'name': 'Synthetic physical goods', 'type': 'consu'})
        cls.origin, cls.destination = e['mg.location'].create([
            {'name': code, 'code': code, 'country_id': e.ref('base.my').id, 'kind': 'port'}
            for code in ('RFQ-LOAD', 'RFQ-UNLOAD')
        ])
        cls.shipment = e['mg.shipment'].with_user(cls.awarder).create({
            'partner_id': cls.vendor.id, 'origin_id': cls.origin.id, 'destination_id': cls.destination.id,
        })
        cls.leg = e['mg.shipment.leg'].with_user(cls.awarder).create({
            'shipment_id': cls.shipment.id, 'mode': 'sea', 'name': 'Synthetic RFQ sea leg',
            'origin_id': cls.origin.id, 'destination_id': cls.destination.id,
            'mg_sea_payer': 'company', 'mg_sea_responsibility_ref': 'SYNTH CONTRACT 001',
        })
        cls.today = fields.Date.today()
        cls.qualification = cls._qualify(cls.vendor)
        cls._qualify(cls.alt)

    @classmethod
    def _qualify(cls, vendor):
        row = cls.env['mg.sea.provider.qualification'].with_user(cls.buyer).create({
            'partner_id': vendor.id, 'role': 'ocean_line', 'origin_id': cls.origin.id,
            'destination_id': cls.destination.id, 'valid_from': cls.today,
            'valid_until': cls.today + timedelta(days=3), 'insurance_until': cls.today + timedelta(days=3),
            'reference': 'SYNTH QUAL', 'insurance_reference': 'SYNTH INS', 'operational_reference': 'SYNTH OP',
        })
        row.with_user(cls.awarder).action_approve()
        return row

    def _line(self, product=None):
        product = product or self.service
        return {'product_id': product.id, 'product_uom_id': product.uom_id.id, 'product_qty': 1, 'price_unit': 50}

    def _purchase(self, vendor=None, product=None, linked=True, **extra):
        vals = {'partner_id': (vendor or self.vendor).id, 'order_line': [Command.create(self._line(product))]}
        if linked:
            vals.update(mg_sea_leg_id=self.leg.id, mg_sea_provider_role='ocean_line', mg_sea_service_date=self.today)
        return self.env['purchase.order'].with_user(self.buyer).create(dict(vals, **extra))

    def test_native_rfq_and_single_award_without_stock_or_invoice(self):
        self.env.company.po_double_validation = 'one_step'
        rfq = self._purchase()
        alternative = self._purchase(vendor=self.alt)
        self.assertEqual(rfq.state, 'draft')
        with self.assertRaises(AccessError), self.cr.savepoint():
            rfq.button_confirm()
        rfq.with_user(self.awarder).button_confirm()
        self.assertEqual(rfq.state, 'purchase')
        self.assertEqual(rfq.mg_sea_award_qualification_id, self.qualification)
        self.assertFalse(rfq.invoice_ids)
        if 'picking_ids' in rfq._fields:
            self.assertFalse(rfq.picking_ids)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            alternative.with_user(self.awarder).button_confirm()
        self.assertEqual(alternative.state, 'draft')
        with self.assertRaises(AccessError), self.cr.savepoint():
            rfq.order_line.write({'price_unit': 55})

    def test_no_mixed_goods_and_preserve_regular_purchase(self):
        ordinary = self._purchase(product=self.goods, linked=False)
        self.assertEqual(ordinary.state, 'draft')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._purchase(mg_sea_service_date=self.today - timedelta(days=1))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._purchase(product=self.goods)
        rfq = self._purchase()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            rfq.write({'order_line': [Command.create(self._line(self.goods))]})
        self.assertEqual(rfq.order_line.product_id, self.service)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            rfq.write({'order_line': [Command.clear()]})

    def test_payer_independence_qualification_revocation_and_api_guards(self):
        self.leg.with_user(self.awarder).write({'mg_sea_payer': 'supplier'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._purchase()
        self.leg.with_user(self.awarder).write({'mg_sea_payer': 'customer'})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._purchase()
        self.leg.with_user(self.awarder).write({'mg_sea_payer': 'company'})
        ordinary = self._purchase(linked=False)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            ordinary.write({'mg_sea_leg_id': self.leg.id, 'mg_sea_provider_role': 'ocean_line',
                            'mg_sea_service_date': self.today, 'state': 'purchase'})
        rfq = self._purchase()
        with self.assertRaises(AccessError), self.cr.savepoint():
            rfq.with_user(self.purchase_only).write({'state': 'purchase'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            rfq.with_context(_mg_sea_workflow=True).write({'state': 'purchase'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            rfq.write({'partner_id': self.alt.id})
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._purchase()
        self.qualification.with_user(self.awarder).action_revoke()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            rfq.with_user(self.awarder).button_confirm()
        self.assertEqual(rfq.state, 'draft')
