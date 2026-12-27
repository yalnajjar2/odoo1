from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestVoyageRegister(TransactionCase):
    def test_only_maritime_menu_selects_register(self):
        action = self.env.ref('mg_majestic_release.action_maritime_voyage_register')
        self.assertEqual(self.env.ref('mg_maritime_core.menu_voyages').action, action)
        self.assertEqual(self.env.ref('mg_voyage.menu_voyages').action,
                         self.env.ref('mg_voyage.action_voyages'))
        original = self.env.ref('mg_voyage.action_voyages')
        self.assertEqual(set(action.view_mode.split(',')), set(original.view_mode.split(',')))
        self.assertEqual(action.view_mode.split(',')[0], 'list')
        model = self.env['mg.voyage'].with_context(lang='en_US')
        register = etree.fromstring(model.get_view(action.view_id.id, 'list')['arch'].encode())
        standard = etree.fromstring(model.get_view(self.env.ref('mg_voyage.voyage_list').id,
                                                   'list')['arch'].encode())
        self.assertFalse(register.xpath("./field[@name='amount']"))
        self.assertTrue(standard.xpath("./field[@name='amount']"))
        self.assertEqual(register.xpath("./field[@name='actual_start']/@string"), ['Actual Voyage Start'])
        self.assertEqual(register.xpath("./field[@name='state']/@widget"), ['badge'])

    def test_arabic_dates_and_finance_filter_remain_distinct(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_majestic_release')._update_translations(['ar_001'])
        action = self.env.ref('mg_majestic_release.action_maritime_voyage_register')
        model = self.env['mg.voyage'].with_context(lang='ar_001')
        arch = etree.fromstring(model.get_view(action.search_view_id.id, 'search')['arch'].encode())
        self.assertEqual(arch.xpath("//filter[@date='planned_start']/@string"), ['بداية الرحلة المخططة'])
        self.assertEqual(arch.xpath("//filter[@date='actual_start']/@string"), ['بداية الرحلة الفعلية'])
        self.assertEqual(arch.xpath("//filter[@name='awaiting_finance']/@domain"),
                         ["[('state', '=', 'financial_review')]"])
