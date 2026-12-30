"""Opt-in native Community browser evidence for independent delivery review."""
from odoo import Command
from odoo.tests import HttpCase, tagged

from odoo.addons.mg_general_cargo.tests.common import CargoFixture

from .test_delivery import MODULE, TestMaritimeCustomerReceipt


@tagged('post_install', '-at_install', '-standard', 'mg_contractual_browser')
class TestContractualDeliveryBrowser(CargoFixture, HttpCase):
    _transit = TestMaritimeCustomerReceipt._transit
    _doc = TestMaritimeCustomerReceipt._doc
    _receipt = TestMaritimeCustomerReceipt._receipt

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        reviewer = cls.env.ref(MODULE + '.group_delivery_reviewer')
        for actor in cls.approver | cls.manager:
            actor.write({'group_ids': [Command.link(reviewer.id)]})
        cls.env['res.lang']._activate_lang('ar_001')
        cls.env['ir.module.module'].search([('state', '=', 'installed')])._update_translations(
            filter_lang=['ar_001'], overwrite=True)

    def _browser_review(self, action, record, witness, rtl):
        route = '/odoo/action-%s/%s' % (self.env.ref(MODULE + '.' + action).id, record.id)
        direction = 'rtl' if rtl else 'ltr'
        code = """
            const form = document.querySelector('.o_form_view');
            if (getComputedStyle(form).direction !== '%s') {
                throw new Error('Incorrect language layout direction');
            }
            const action = form.querySelector('button[name="action_approve"]');
            if (!action || !action.getClientRects().length) {
                throw new Error('Independent reviewer cannot see approval action');
            }
            if (%s && !/[\u0600-\u06ff]/.test(action.innerText)) {
                throw new Error('Approval action not translated');
            }
            console.log('test successful');
        """ % (direction, 'true' if rtl else 'false')
        self.browser_js(route, code, ready="""!!document.querySelector(
            '.o_form_view button[name="action_approve"]')""",
            login=witness.login, timeout=120)

    def _scenario(self, language):
        self.approver.lang = language
        self.manager.lang = language
        shipment, leg = self._transit()
        line = shipment.line_ids
        voyage = self._voyage(with_cargo=False)
        cargo = self._allocation(voyage, shipment=shipment)
        voyage.action_plan()
        quota = self._as(self.env['mg.maritime.delivery.quota']).create({
            'cargo_id': cargo.id, 'shipment_id': shipment.id, 'line_id': line.id,
            'uom_id': line.uom_id.id, 'quantity': 12,
            'contract_reference': 'DEMO-CONTRACT-102',
            'responsibility_clause': 'Synthetic final-delivery responsibility only',
        })
        self._browser_review('quota_staff_action', quota, self.approver,
                             language == 'ar_001')
        self._as(quota, self.approver).action_approve()
        receipt = self._receipt(shipment, leg, self._doc(shipment, 'DEMO-POD-102'), 12)
        self._as(receipt, self.approver).action_confirm()
        attribution = self._as(self.env['mg.maritime.delivery.attribution']).create({
            'quota_id': quota.id, 'receipt_id': receipt.id, 'quantity': 12,
        })
        self._browser_review('attribution_staff_action', attribution, self.manager,
                             language == 'ar_001')

    def test_reviewer_en(self):
        self._scenario('en_US')

    def test_reviewer_ar(self):
        self._scenario('ar_001')
