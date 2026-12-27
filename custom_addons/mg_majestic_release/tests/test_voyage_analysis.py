from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestVoyageAnalysisUX(TransactionCase):
    def test_analysis_is_scoped_and_hides_the_approval_amount(self):
        action = self.env.ref('mg_majestic_release.action_maritime_voyage_register')
        configured = {mode: view for view, mode in action.views}
        shared = self.env.ref('mg_voyage.action_voyages')
        self.assertEqual([mode for _, mode in action.views],
                         ['list', 'kanban', 'calendar', 'pivot', 'graph', 'form'])
        for mode, xmlid in (('graph', 'view_maritime_voyage_count_graph'),
                            ('pivot', 'view_maritime_voyage_count_pivot')):
            view = self.env.ref(f'mg_majestic_release.{xmlid}')
            self.assertEqual(configured[mode], view.id)
            self.assertNotIn(view.id, [identifier for identifier, _ in shared.views])
            tree = etree.fromstring(self.env['mg.voyage'].get_view(view.id, mode)['arch'].encode())
            self.assertEqual(tree.xpath("./field[@name='amount']/@invisible"), ['1'])
            self.assertFalse(tree.xpath("./field[@type='measure' and not(@invisible='1')]"))

    def test_native_arabic_calendar_uses_planned_dates_only(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_majestic_release')._update_translations(filter_lang='ar_001')
        view = self.env.ref('mg_majestic_release.view_maritime_voyage_plan_calendar')
        tree = etree.fromstring(self.env['mg.voyage'].with_context(lang='ar_001')
                                .get_view(view.id, 'calendar')['arch'].encode())
        self.assertEqual(tree.get('string'), 'تقويم الرحلات البحرية المخططة')
        self.assertEqual(tree.get('date_start'), 'planned_start')
        self.assertEqual(tree.get('date_stop'), 'planned_end')
