"""Opt-in native Community browser evidence for independent delivery review."""
from base64 import b64decode
from pathlib import Path
from unittest.mock import patch

from odoo import Command, tools
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser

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

    def _browser_review(self, action, shipment, record, witness, rtl):
        # On the native nested route Odoo uses the preceding shipment id as
        # active_id, just like entering the scoped action from the shipment.
        route = '/odoo/mg.shipment/%s/action-%s/%s' % (
            shipment.id, self.env.ref(MODULE + '.' + action).id, record.id,
        )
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
        # Capture the asserted page while HttpCase still has Chromium open.
        capture_dir = Path(tools.config['screenshots'])
        filename = '%s-%s.png' % ('ar' if rtl else 'en', action)
        wait_code_ok = ChromeBrowser._wait_code_ok

        def check_and_capture(browser, *args, **kwargs):
            result = wait_code_ok(browser, *args, **kwargs)
            screenshot = browser.take_screenshot(prefix='verified_')
            self.assertIsNotNone(screenshot, 'Chromium did not return a screenshot request')
            image = b64decode(screenshot.result(timeout=15)['data'], validate=True)
            self.assertTrue(image.startswith(bytes.fromhex('89504e470d0a1a0a')))
            capture_dir.mkdir(parents=True, exist_ok=True)
            (capture_dir / filename).write_bytes(image)
            return result

        with patch.object(ChromeBrowser, '_wait_code_ok', check_and_capture):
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
        self._browser_review('quota_staff_action', shipment, quota, self.approver,
                             language == 'ar_001')
        self._as(quota, self.approver).action_approve()
        receipt = self._receipt(shipment, leg, self._doc(shipment, 'DEMO-POD-102'), 12)
        self._as(receipt, self.approver).action_confirm()
        attribution = self._as(self.env['mg.maritime.delivery.attribution']).create({
            'quota_id': quota.id, 'receipt_id': receipt.id, 'quantity': 12,
        })
        self._browser_review('attribution_staff_action', shipment, attribution, self.manager,
                             language == 'ar_001')

    def test_reviewer_en(self):
        self._scenario('en_US')

    def test_reviewer_ar(self):
        self._scenario('ar_001')
