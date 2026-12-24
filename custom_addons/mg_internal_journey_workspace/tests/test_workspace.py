import os
from unittest.mock import patch

from odoo.exceptions import AccessError, UserError
from odoo.tests import HttpCase, tagged
from odoo.tests.common import ChromeBrowser
from odoo.addons.mg_internal_route_suitability.tests.test_suitability import TestInternalRouteSuitability


@tagged('post_install', '-at_install')
class TestInternalJourneyWorkspace(TestInternalRouteSuitability, HttpCase):

    def test_original_links_and_authorization(self):
        trip, custody, _reviewer = self._route_fixture()
        originals = trip.mg_internal_trip_order_id
        counts = {model: self.env[model].search_count([]) for model in (
            'stock.picking', 'stock.move', 'account.move', 'mg.transport.trip',
        )}
        self.assertEqual(trip.mg_journey_attention, 'route_hold')
        workspace = trip.action_mg_journey_workspace()
        self.assertEqual((workspace['res_model'], workspace['res_id']), (trip._name, trip.id))
        self.assertEqual(trip.action_mg_journey_open_loading()['res_id'], originals.mg_internal_loading_id.id)
        self.assertEqual(trip.action_mg_journey_open_destination()['res_id'], originals.mg_internal_receiving_id.id)
        self.assertEqual(trip.action_mg_journey_open_plan()['res_id'], trip.mg_dispatch_plan_id.id)
        with self.assertRaises(UserError), self.cr.savepoint():
            trip.action_mg_journey_open_receipt()
        outsider = trip.with_user(self.env.ref('base.public_user'))
        for operation in ('action_mg_journey_workspace', 'action_mg_journey_open_loading',
                          'action_mg_journey_open_destination', 'action_mg_journey_open_plan'):
            with self.assertRaises(AccessError), self.cr.savepoint():
                getattr(outsider, operation)()
        self.assertEqual({model: self.env[model].search_count([]) for model in counts}, counts)
        self.assertEqual(trip.state, 'assigned')
        self.assertFalse(trip.actual_start or trip.settlement_move_id)

    def test_workspace_desktop_and_mobile(self):
        if os.getenv('MG_JOURNEY_BROWSER') != '1':
            self.skipTest('Browser QA is enabled explicitly for this isolated test.')
        trip, _custody, reviewer = self._route_fixture()
        act = self.env.ref('mg_land_transport.action_transport_trip')
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('name', '=', 'mg_internal_journey_workspace'),
        ])._update_translations(filter_lang='ar_001')
        original = ChromeBrowser._wait_code_ok
        for key, size, locale, expected in (
                ('workspace_en_desktop', '1280,1120', 'en_US', 'Internal journey workspace'),
                ('workspace_ar_mobile', '390,900', 'ar_001', 'مركز الرحلة الداخلية')):
            actor = reviewer if locale == 'ar_001' else trip.env.user
            actor.sudo().lang = locale
            actor.sudo().flush_recordset()
            self.env['res.partner'].flush_model(['lang'])
            self.browser_size = size

            def capture(browser, script, timeout, error_checker=None):
                value = original(browser, script, timeout, error_checker=error_checker)
                browser.take_screenshot(prefix=key + '_').result(timeout=16)
                return value

            script = """
                (async()=>{
                    const btn = document.querySelector('button[name="action_mg_journey_workspace"]');
                    if (!btn) throw new Error('No workspace button');
                    btn.click();
                    for(let i=0;i<100 && !document.querySelector('.o_mg_journey_hero');i++){
                        await new Promise(resolve=>setTimeout(resolve,80));
                    }
                    const hero=document.querySelector('.o_mg_journey_hero');
                    if(!hero || !hero.innerText.includes(%s)) throw new Error('Workspace not rendered in expected language');
                    const grid=document.querySelector('.o_mg_journey_grid');
                    if(grid.querySelectorAll('section').length!==4) throw new Error('Missing stage cards');
                    const cols=getComputedStyle(grid).gridTemplateColumns.split(' ').length;
                    if(window.innerWidth < 500 && cols!==1) throw new Error('Expected one responsive column');
                    if(window.innerWidth > 1000 && cols!==2) throw new Error('Expected two desktop columns');
                    if(window.innerWidth < 500 && getComputedStyle(grid).direction!=='rtl') throw new Error('Expected Arabic RTL');
                    if(!document.querySelector('button[name="action_mg_journey_open_loading"]')) throw new Error('Source link missing');
                    await document.fonts.ready;
                    console.log('test successful');
                })();
            """ % repr(expected)
            with patch.object(ChromeBrowser, '_wait_code_ok', capture):
                self.browser_js(f'/odoo/action-{act.id}/{trip.id}', script,
                                ready='!!document.querySelector("button[name=action_mg_journey_workspace]")',
                                login=actor.login, timeout=30)
