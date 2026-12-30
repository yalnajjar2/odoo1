from datetime import timedelta
from unittest.mock import patch

from odoo import Command, fields

from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import ChromeBrowser


@tagged('post_install', '-at_install')
class TestMaritimeVisual(HttpCase):
    def test_responsive_bilingual_visual_and_drilldown(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('state', '=', 'installed'), ('name', '=like', 'mg_%'),
        ])._update_translations(filter_lang='ar_001')
        company = self.env['res.company'].create({'name': 'الأسطول التجريبي / Demo Fleet'})
        fixture = self.env['mg.vessel'].with_company(company).env
        vessel_type = fixture['mg.vessel.type'].create({
            'name': 'General Cargo / بضائع عامة', 'company_id': company.id,
            'block_critical_maintenance': False,
        })
        vessels = fixture['mg.vessel'].create([
            {'name': 'السفينة النموذجية 01 / Horizon', 'code': 'MG-UX-01', 'company_id': company.id,
             'vessel_type_id': vessel_type.id, 'operational_state': 'available'},
            {'name': 'السفينة النموذجية 02 / Meridian', 'code': 'MG-UX-02', 'company_id': company.id,
             'vessel_type_id': vessel_type.id, 'operational_state': 'maintenance'},
        ])
        country = self.env.ref('base.my')
        locations = fixture['mg.location'].create([
            {'name': 'ميناء تجريبي أ / Port A', 'code': 'UI-PA', 'kind': 'port', 'company_id': company.id,
             'country_id': country.id},
            {'name': 'ميناء تجريبي ب / Port B', 'code': 'UI-PB', 'kind': 'port', 'company_id': company.id,
             'country_id': country.id},
        ])
        for number, day in enumerate((-2, 2), start=1):
            start = fields.Datetime.now() + timedelta(days=day)
            voyage = fixture['mg.voyage'].create({
                'name': f'MG-DEMO-{number:02d}', 'company_id': company.id, 'vessel_id': vessels[0].id,
                'origin_id': locations[0].id, 'destination_id': locations[1].id,
                'planned_start': start, 'planned_end': start + timedelta(hours=8),
            })
            voyage.action_plan()
        empty_company = self.env['res.company'].create({'name': 'شركة اختبار إضافية / Empty Fleet'})
        certificate_type = fixture['mg.marine.certificate.type'].create({
            'name': 'Test certificate', 'code': 'DEMO-CERT', 'company_id': company.id,
        })
        today = fields.Date.today()
        for days, ref in ((-1, 'DEMO-EXPIRED'), (3, 'DEMO-DUE')):
            fixture['mg.vessel.certificate'].create({
                'vessel_id': vessels[0].id, 'certificate_type_id': certificate_type.id,
                'reference': ref, 'company_id': company.id,
                'valid_from': today - timedelta(days=10), 'valid_until': today + timedelta(days=days),
            })
        company_domain = [('company_id', '=', company.id)]
        self.assertEqual(fixture['mg.vessel'].search_count(company_domain), 2)
        self.assertEqual(fixture['mg.vessel'].search_count(
            company_domain + [('operational_state', '=', 'available')],
        ), 1)
        action = self.env.ref('mg_maritime_dashboard.action_maritime_control_center')
        for variant, lang, direction, size, cols in (
            ('mobile-ar', 'ar_001', 'rtl', '390,844', 2),
            ('desktop-ar', 'ar_001', 'rtl', '1440,1050', 5),
            ('desktop-en', 'en_US', 'ltr', '1440,1050', 5),
        ):
            user = new_test_user(self.env, login='mg_visual_' + variant, lang=lang,
                                 groups='mg_logistics_core.group_logistics_user', company_id=company.id,
                                 company_ids=[Command.set((company | empty_company).ids)])
            self.browser_size = size
            original = ChromeBrowser._wait_ready

            def capture(browser, code):
                ready = original(browser, code)
                if ready and code:
                    result = browser.take_screenshot(prefix='majestic_followup_' + variant.replace('-', '_') + '_')
                    if result:
                        result.result(timeout=12)
                return ready

            ready = "Boolean(document.querySelector('.o_mg_maritime_status_track'))"
            with patch.object(ChromeBrowser, '_wait_ready', capture):
                self.browser_js('/odoo/action-%s' % action.id, f"""
                    (async () => {{
                        const root = document.querySelector('.o_mg_maritime_workspace');
                        if (root.dir !== {direction!r}) throw Error('Unexpected UI direction');
                        const grid = root.querySelector('.o_mg_maritime_metrics');
                        if (getComputedStyle(grid).gridTemplateColumns.split(' ').length !== {cols})
                            throw Error('Unexpected responsive column count');
                        if (root.scrollWidth > root.clientWidth + 1 ||
                            grid.scrollWidth > grid.clientWidth + 1) throw Error('Horizontal overflow');
                        const alerts = root.querySelector('.o_mg_maritime_alerts');
                        if (!alerts.textContent.includes({('يتطلب متابعة' if lang == 'ar_001' else 'Requires follow-up')!r}))
                            throw Error('Follow-up headline is not localized: ' + alerts.textContent);
                        const lateRow = alerts.querySelector('[data-attention="late_departures"] .o_mg_maritime_voyage');
                        if (!lateRow || !lateRow.textContent.includes('MG-DEMO-01')) throw Error('Expected real overdue voyage');
                        const alertsStyle = getComputedStyle(alerts);
                        if (parseFloat(alertsStyle.borderInlineStartWidth) <=
                            parseFloat(alertsStyle.borderInlineEndWidth))
                            throw Error('Follow-up section has lost its leading-edge indicator');
                        const followupButton = alerts.querySelector('.o_mg_maritime_text_button');
                        const followupBounds = followupButton.getBoundingClientRect();
                        if (followupBounds.width < 44 || followupBounds.height < 44)
                            throw Error('Follow-up touch target too small');
                        if (window.innerWidth <= 420) {{
                            const date = lateRow.querySelector('time');
                            const detail = lateRow.querySelector('.o_mg_maritime_voyage_main');
                            if (!date || date.getBoundingClientRect().top < detail.getBoundingClientRect().bottom)
                                throw Error('Follow-up date does not stack on narrow screens');
                        }}
                        const certificate = alerts.querySelector('[data-attention="due"] .o_mg_maritime_voyage');
                        if (!certificate || !certificate.textContent.includes('DEMO-DUE') ||
                            !certificate.querySelector('time').textContent.trim())
                            throw Error('Expected real due certificate and formatted date');
                        const selectCompany = async (id, expected) => {{
                            const select = root.querySelector('select');
                            select.value = id;
                            select.dispatchEvent(new Event('change', {{ bubbles: true }}));
                            for (let i=0; i<100; i++) {{
                                if (root.querySelector('select')?.value === id &&
                                    root.querySelectorAll('[data-attention="late_departures"] .o_mg_maritime_voyage').length === expected)
                                    return;
                                await new Promise(resolve => setTimeout(resolve, 100));
                            }}
                            throw Error('Company filter did not update the work queue');
                        }};
                        await selectCompany({str(empty_company.id)!r}, 0);
                        await selectCompany('', 1);
                        const bar = root.querySelector('.o_mg_maritime_status_track span');
                        if (!bar || bar.style.inlineSize !== '50%') throw Error('Chart not driven by native counts');
                        const statusText = root.querySelector('.o_mg_maritime_statuses').textContent;
                        if (!statusText.includes({('متاح' if lang == 'ar_001' else 'Available')!r}))
                            throw Error('Fleet status not localized: ' + statusText);
                        const intro = root.querySelector('.o_mg_maritime_intro').textContent;
                        if (!intro.includes({('المغادرات المخططة' if lang == 'ar_001' else 'upcoming departures')!r}))
                            throw Error('Intro translation missing: ' + intro);
                        for (const [group, count] of [['fleet', 4], ['voyages', 5], ['certificates', 3], ['overview', 5]]) {{
                            const filter = root.querySelector('[data-metric-group="' + group + '"]');
                            filter.click();
                            await new Promise(requestAnimationFrame);
                            await new Promise(requestAnimationFrame);
                            if (filter.getAttribute('aria-pressed') !== 'true' ||
                                root.querySelectorAll('[data-metric]').length !== count) throw Error('Metric switch failed: ' + group);
                            if (root.scrollWidth > root.clientWidth + 1) throw Error('Metric group overflow: ' + group);
                            if (group === 'voyages') {{
                                const late = root.querySelector('[data-metric="late_departures"]');
                                if (!late || !['1', '١'].includes(late.querySelector('bdi').textContent.trim()))
                                    throw Error('Late departure count not displayed');
                                if (!late.textContent.includes({('المغادرات المتأخرة' if lang == 'ar_001' else 'Overdue departures')!r}))
                                    throw Error('Voyage metric is not localized');
                            }}
                        }}
                        const trace = root.querySelector('[data-metric="fleet"]');
                        if (trace.getBoundingClientRect().height < 44 || trace.getBoundingClientRect().width < 44)
                            throw Error('Touch target too small');
                        trace.focus();
                        if (document.activeElement !== trace || getComputedStyle(trace).outlineStyle === 'none')
                            throw Error('Keyboard focus is not visible');
                        trace.click();
                        for (let i=0; i<100 && !document.querySelector('.o_list_view'); i++)
                            await new Promise(resolve => setTimeout(resolve,100));
                        if (!document.querySelector('.o_list_view')) throw Error('Drill-down failed');
                        console.log('test successful');
                    }})().catch(e=>console.error(e))
                """, ready=ready,
                    login=user.login, cookies={'cids': f'{company.id}-{empty_company.id}'}, timeout=65)
