from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestEstimateUX(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['res.lang']._activate_lang('ar_001')
        cls.env.ref('base.module_mg_voyage_estimation')._update_translations(filter_lang='ar_001')

    def _view(self, kind, lang):
        view = self.env.ref(f'mg_voyage_estimation.voyage_estimate_{kind}')
        model = self.env[view.model].with_context(lang=lang)
        return etree.fromstring(model.get_view(view.id, kind)['arch'].encode())

    def test_version_analytics_do_not_offer_monetary_measures(self):
        monetary = {
            name for name, field in self.env['mg.voyage.estimate']._fields.items()
            if field.type == 'monetary' and field.store and field.aggregator
        }
        self.assertIn('voyage_revenue', monetary)
        for lang, title in (
            ('en_US', 'Count of Estimate Versions by Kind and Stage'),
            ('ar_001', 'عدد إصدارات التقدير حسب النوع والمرحلة'),
        ):
            for kind in ('pivot', 'graph'):
                with self.subTest(lang=lang, kind=kind):
                    tree = self._view(kind, lang)
                    self.assertEqual(tree.get('string'), title)
                    hidden = set(tree.xpath('./field[@type="measure" and @invisible="1"]/@name'))
                    self.assertFalse(monetary - hidden)
                    self.assertFalse(tree.xpath('./field[@type="measure" and not(@invisible="1")]'))
                    if kind == 'pivot':
                        self.assertEqual(tree.get('display_quantity'), '1')

    def test_forecast_amounts_and_posted_results_remain_in_separate_views(self):
        listing = self._view('list', 'ar_001')
        self.assertEqual(listing.xpath('./field[@name="currency_id"]/@string'), ['عملة التقدير'])
        self.assertEqual(listing.xpath('./field[@name="voyage_revenue"]/@string'), ['الإيراد التقديري'])
        self.assertFalse(listing.xpath('./field[@sum]'))
        self.assertFalse(listing.xpath('./field[starts-with(@name, "actual_")]'))
        form = self._view('form', 'ar_001')
        actual = form.xpath('.//page[@name="accounting_actuals"]')[0]
        self.assertEqual(actual.get('string'), 'النتائج المحاسبية التحليلية المرحّلة')
        self.assertEqual(actual.xpath('.//field[@name="actual_currency_id"]/@string'), ['عملة محاسبة الشركة'])
        self.assertTrue(actual.xpath('.//button[@name="action_actual_lines"]'))
