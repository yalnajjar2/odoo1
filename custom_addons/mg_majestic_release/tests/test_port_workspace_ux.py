from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestPortWorkspaceUX(TransactionCase):
    def test_bilingual_port_forms_and_field_guards(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_majestic_release')._update_translations(filter_lang='ar_001')
        cases = (
            ('mg_voyage_control.port_call_form', 'mg.voyage.port.call', 'form', (
                ("//sheet//field[@name='planned_start']", 'string', 'Planned arrival (ETA)', 'الوصول المخطط (ETA)'),
                ("//sheet//field[@name='actual_arrival']", 'string', 'Actual arrival (ATA)', 'الوصول الفعلي (ATA)'),
                ("//sheet//field[@name='actual_arrival']", 'readonly', '1', '1'),
                ("//header/button[@name='action_arrive']", 'invisible',
                 "state != 'planned' or voyage_state != 'in_progress'",
                 "state != 'planned' or voyage_state != 'in_progress'"),
            )),
            ('mg_voyage_control.port_call_calendar', 'mg.voyage.port.call', 'calendar', (
                ('/calendar', 'string', 'Planned port visit calendar', 'تقويم زيارات الموانئ المخططة'),
                ('/calendar', 'date_start', 'planned_start', 'planned_start'),
            )),
            ('mg_port_agency.port_event_form', 'mg.voyage.event', 'form', (
                ("//sheet//field[@name='occurred_at']", 'string', 'Actual occurrence time', 'وقت وقوع الحدث فعليًا'),
                ("//sheet//field[@name='create_date']", 'string', 'Recorded in Odoo at', 'وقت التسجيل في أودو'),
                ("//sheet//field[@name='create_date']", 'readonly', '1', '1'),
                ("//sheet//field[@name='occurred_at']", 'readonly', 'id', 'id'),
            )),
            ('mg_port_agency.port_event_search', 'mg.voyage.event', 'search', (
                ("//filter[@name='port_readiness_notice']", 'string', 'Notices of readiness (NOR)', 'إشعارات الجاهزية (NOR)'),
                ("//filter[@name='port_readiness_notice']", 'domain', "[('agency_event_kind', '=', 'nor')]", "[('agency_event_kind', '=', 'nor')]"),
            )),
            ('mg_port_agency.appointment_form', 'mg.port.agency.appointment', 'form', (
                ("//sheet//field[@name='effective_from']", 'string', 'Appointment valid from', 'بداية السريان'),
                ("//sheet//field[@name='effective_from']", 'readonly',
                 "sealed or state not in ['draft','rejected']", "sealed or state not in ['draft','rejected']"),
            )),
        )
        for ext, model, kind, items in cases:
            for lang, index in [('en_US', 2), ('ar_001', 3)]:
                with self.subTest(view=ext, lang=lang):
                    raw = self.env[model].with_context(lang=lang).get_view(self.env.ref(ext).id, kind)['arch']
                    arch = etree.fromstring(raw.encode())
                    for test in items:
                        nodes = arch.xpath(test[0])
                        self.assertTrue(nodes, test[0])
                        self.assertEqual(nodes[0].get(test[1]), test[index])
