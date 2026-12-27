from lxml import etree

from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestCharteringUX(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager = new_test_user(cls.env, login='charter_ux_manager', groups='mg_chartering.group_chartering_manager')
        cls.operator = new_test_user(cls.env, login='charter_ux_user', groups='mg_chartering.group_chartering_user')
        cls.env['res.lang']._activate_lang('ar_001')
        cls.env.ref('base.module_mg_chartering')._update_translations(filter_lang='ar_001')

    def _view(self, view_type, lang, user=None):
        view = self.env.ref(f'mg_chartering.charter_fixture_{view_type}')
        model = self.env[view.model].with_user(user or self.manager).with_context(lang=lang)
        return etree.fromstring(model.get_view(view.id, view_type)['arch'].encode())

    def test_review_and_fix_are_distinct_in_both_languages(self):
        for lang, approval, fix, linked in (
            ('en_US', 'Approve Commercial Terms', 'Fix Charter and Confirm Sales',
             'Open Linked Sales Document'),
            ('ar_001', 'اعتماد الشروط التجارية', 'تثبيت التأجير وتأكيد البيع',
             'فتح مستند البيع المرتبط'),
        ):
            with self.subTest(lang=lang):
                arch = self._view('form', lang)
                self.assertEqual(arch.xpath('//button[@name="action_approve"]/@string'), [approval])
                self.assertEqual(arch.xpath('//button[@name="action_fix"]/@string'), [fix])
                self.assertEqual(arch.xpath('//button[@name="action_fix"]/@invisible'),
                                 ["state != 'approved'"])
                self.assertEqual(arch.xpath('//button[@name="action_open_sale_order"]/@string'), [linked])
                self.assertFalse(arch.xpath('//button[contains(@name, "invoice")]'))
        ar_heading = self._view('form', 'ar_001')
        self.assertIn('مراجعة التأجير البحري · ماجيستك جلوبل',
                      ar_heading.xpath('//span[@class="o_mg_maritime_eyebrow"]/text()'))
        operator_form = self._view('form', 'ar_001', self.operator)
        self.assertFalse(operator_form.xpath('//button[@name="action_fix"]'))
        search = self._view('search', 'ar_001')
        self.assertEqual(search.xpath('//filter[@name="approved"]/@string'),
                         ['شروط معتمدة بانتظار التثبيت'])
        self.assertEqual(search.xpath('//filter[@name="fixed"]/@string'), ['تأجير مثبت وبيع مؤكّد'])
        self.assertEqual(search.xpath('//filter[@name="laycan"]/@date'), ['laycan_from'])

    def test_gross_sales_value_is_not_a_dashboard_sum(self):
        listing = self._view('list', 'ar_001')
        self.assertEqual(listing.xpath('./field[@name="amount"]/@string'),
                         ['القيمة الإجمالية لمستند البيع المرتبط'])
        self.assertFalse(listing.xpath('./field[@name="amount"]/@sum'))
        for kind in ('graph', 'pivot'):
            arch = self._view(kind, 'ar_001')
            self.assertIn('عدد سجلات التأجير', arch.get('string'))
            self.assertEqual(arch.xpath('./field[@name="amount"]/@invisible'), ['1'])
            self.assertEqual(arch.xpath('./field[@name="cargo_tonnes"]/@invisible'), ['1'])
            self.assertFalse(arch.xpath('./field[@type="measure" and not(@invisible="1")]'))
