from lxml import etree

from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestAgreementUX(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager = new_test_user(cls.env, login='agreements_ux_manager',
                                    groups='mg_vessel_management.group_agreement_manager')
        cls.env['res.lang']._activate_lang('ar_001')
        cls.env.ref('base.module_mg_vessel_management')._update_translations(filter_lang='ar_001')

    def _view(self, key, kind):
        view = self.env.ref('mg_vessel_management.' + key)
        return etree.fromstring(self.env[view.model].with_user(self.manager).with_context(lang='ar_001')
                               .get_view(view.id, kind)['arch'].encode())

    def test_approval_activation_and_contractual_dates_are_distinct(self):
        form = self._view('agreement_form', 'form')
        self.assertIn('اتفاقيات السفن · ماجيستك جلوبل',
                      form.xpath('//span[@class="o_mg_maritime_eyebrow"]/text()'))
        self.assertEqual(form.xpath('//button[@name="action_approve"]/@string'), ['اعتماد شروط الاتفاقية'])
        self.assertEqual(form.xpath('//button[@name="action_activate"]/@string'), ['تفعيل الإصدار المعتمد للاتفاقية'])
        self.assertEqual(form.xpath('//button[@name="action_activate"]/@invisible'), ["state != 'approved'"])
        self.assertEqual(form.xpath('//field[@name="effective_until"]/@string'), ['آخر يوم في السريان التعاقدي'])
        self.assertEqual(form.xpath('//field[@name="superseded_on"]/@string'), ['تاريخ بدء سريان الإصدار البديل'])
        search = self._view('agreement_search', 'search')
        self.assertEqual(search.xpath('//filter[@name="approved_not_active"]/@domain'), ["[('state', '=', 'approved')]"])
        self.assertEqual(search.xpath('//filter[@name="active"]/@domain'), ["[('state', '=', 'active')]"])

    def test_amendment_wizard_creates_draft_without_activation(self):
        wizard = self._view('amendment_form', 'form')
        self.assertEqual(wizard.xpath('//button[@name="action_create"]/@string'), ['إنشاء المسودة دون تفعيل'])
        self.assertFalse(wizard.xpath('//button[@name="action_activate"]'))
        self.assertEqual(wizard.xpath('//field[@name="effective_from"]/@string'), ['بداية السريان المقترحة'])
