from lxml import etree
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestBunkerUX(TransactionCase):
    def test_terminology_and_controls(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_bunker')._update_translations(filter_lang='ar_001')
        cases = (
          ('reading_form', 'mg.bunker.reading', "//field[@name='observed_at']", 'Measured At', 'وقت القياس الفعلي', {'edit': '0', 'delete': '0'}),
          ('comparison_form', 'mg.bunker.stock.comparison', "//field[@name='compared_at']", 'Inventory Snapshot At', 'وقت التقاط رصيد المخزون', {'create':'0','edit':'0','delete':'0'}),
          ('rob_form', 'mg.bunker.rob.wizard', "//button[@name='action_lines']", 'Open Source Stock Moves', 'فتح حركات المخزون الأصلية', {}),
          ('comparison_wizard_form', 'mg.bunker.comparison.wizard', "//button[@name='action_capture']", 'Save Snapshot Comparison', 'حفظ مقارنة الرصيد الملتقط', {}),
        )
        for ext, model, selector, en, ar, guards in cases:
            for lang, expected in [('en_US', en), ('ar_001', ar)]:
                with self.subTest(view=ext, lang=lang):
                    raw=self.env[model].with_context(lang=lang).get_view(self.env.ref('mg_bunker.'+ext).id,'form')['arch']
                    root=etree.fromstring(raw.encode())
                    self.assertEqual(root.xpath(selector)[0].get('string'), expected)
                    for key, value in guards.items():
                        self.assertEqual(root.get(key),value)
                    if ext == 'rob_form':
                        self.assertEqual(
                            root.xpath('//p[@class="text-muted small"]')[0].text,
                            'The expected closing quantity starts from the opening field reading and uses completed stock moves. The difference is not a posting or an approved adjustment.'
                            if lang == 'en_US' else
                            'تُحتسب الكمية الختامية المتوقعة من القراءة الافتتاحية وحركات المخزون المنجزة. ولا يُعد الفرق قيدًا محاسبيًا أو تسوية مخزون معتمدة.',
                        )
