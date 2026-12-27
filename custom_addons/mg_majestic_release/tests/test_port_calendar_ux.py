from ast import literal_eval

from lxml import etree

from odoo.tests import TransactionCase, tagged
from odoo.addons.mg_voyage_control.tests.common import VoyageFixture


@tagged('post_install', '-at_install')
class TestPortCalendarUX(VoyageFixture, TransactionCase):
    def test_planned_calendar_and_actual_register_are_distinct(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_majestic_release')._update_translations(filter_lang='ar_001')
        planned = self.env.ref('mg_majestic_release.action_maritime_planned_port_calendar')
        actual = self.env.ref('mg_majestic_release.action_maritime_actual_port_register')
        self.assertEqual(planned.with_context(lang='ar_001').name,
                         'تقويم زيارات الموانئ المخططة (ETA / ETD)')
        model = self.env['mg.voyage.port.call'].with_context(lang='ar_001')
        cal = etree.fromstring(model.get_view(planned.view_id.id, 'calendar')['arch'].encode())
        self.assertEqual(cal.get('date_start'), 'planned_start')
        self.assertEqual(cal.get('date_stop'), 'planned_end')
        self.assertEqual([cal.get(flag) for flag in ('create', 'edit', 'delete', 'quick_create')], ['0'] * 4)
        listing = etree.fromstring(model.get_view(actual.view_id.id, 'list')['arch'].encode())
        self.assertFalse(listing.xpath('./field[@name="planned_start" or @name="planned_end"]'))
        self.assertEqual(listing.xpath('./field[@name="actual_departure"]/@string'),
                         ['المغادرة المسجّلة (ATD)'])
        search = etree.fromstring(model.get_view(actual.search_view_id.id, 'search')['arch'].encode())
        self.assertEqual(search.xpath('//filter[@name="actual_port_arrival"]/@date'), ['actual_arrival'])
        self.assertNotEqual(self.env.ref('mg_voyage_control.menu_port_calls').action, planned)

    def test_native_arrival_records_and_vessel_scope(self):
        visible_voyage = self._voyage(with_cargo=False, voyage_type='ballast')
        visible = self._port_call(visible_voyage)
        hidden_voyage = self._voyage(with_cargo=False, voyage_type='ballast', vessel_id=self.vessel_b.id)
        hidden = self._port_call(hidden_voyage)
        control = self.env.ref('mg_majestic_release.action_maritime_actual_port_register')
        domain = literal_eval(control.domain) + [('id', 'in', (visible | hidden).ids)]
        model = self._as(self.env['mg.voyage.port.call'])
        self.assertFalse(model.search(domain))
        initial = (visible.planned_start, visible.planned_end)
        self._start(visible_voyage)
        self._start(hidden_voyage)
        visible.action_arrive()
        hidden.action_arrive()
        self.assertFalse(visible.actual_departure)
        self.assertNotEqual(visible.actual_arrival, visible.planned_start)
        self.assertEqual(set(model.search(domain).ids), {visible.id, hidden.id})
        self.assertEqual(self._as(model, self.scoped).search(domain), visible)
        visible.action_depart()
        self.assertGreaterEqual(visible.actual_departure, visible.actual_arrival)
        self.assertEqual((visible.planned_start, visible.planned_end), initial)
