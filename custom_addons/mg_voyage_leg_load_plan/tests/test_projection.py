import os
from unittest.mock import patch

from odoo import Command
from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tests.common import ChromeBrowser
from odoo.addons.mg_voyage.tests.test_voyage import TestVoyage

from ..models.projection import project


@tagged('post_install','-at_install')
class TestMaritimeLoadProjection(TestVoyage, HttpCase):
    def test_app_card_description_renders_for_both_languages(self):
        self.env['res.lang']._activate_lang('ar_001')
        module = self.env.ref('base.module_mg_voyage_leg_load_plan')
        module._update_translations(filter_lang='ar_001')
        for lang, expected in (
            ('en_US', 'Review the planned tonnage'),
            ('ar_001', 'اعرض الوزن المخطط'),
        ):
            with self.subTest(lang=lang):
                module.invalidate_recordset(['description_html'])
                description = module.with_context(lang=lang).description_html
                self.assertIn(expected, description)
                self.assertNotIn('system-message', description)
                self.assertNotIn('|---|', description)

    def test_many_buyers_and_multiple_discharge_ports(self):
        legs = [(1,2,0,1),(2,3,1,2),(3,4,2,3)]
        cargo = [([(1,3)],30,101), ([(2,4)],40,102), ([(3,4)],20,101)]
        self.assertEqual(project(legs,cargo,1,4),(True,[(30,1,1),(70,2,2),(60,2,2)],0))

    def test_repeated_port_and_partial_mapping_do_not_guess(self):
        legs = [(1,2,0,1),(2,1,1,2),(1,3,2,3),(3,4,3,4)]
        cargo = [([(1,4)],50,101), ([(2,3)],40,102), ([],9,103),
                 ([(2,3),(3,4)],11,104)]
        self.assertEqual(project(legs,cargo,1,4),(True,[(0,0,0),(40,1,1),(40,1,1),(0,0,0)],3))

    def test_disconnected_and_overlap_have_no_projection(self):
        self.assertEqual(project([(1,2,0,2),(3,4,2,3)],[],1,4),(False,[],0))
        self.assertEqual(project([(1,2,0,3),(2,4,2,4)],[],1,4),(False,[],0))

    def _assert_native_projection(self):
        env = self.env
        env.user.sudo().group_ids = [Command.link(env.ref('mg_logistics_core.group_logistics_manager').id)]
        voyage = self._voyage()
        before = env['account.move'].search_count([])
        via1, via2 = env['mg.location'].create([
            {'name': 'First intermediate port', 'code': 'TEST-LEG-V1', 'kind': 'port', 'country_id': env.ref('base.tr').id},
            {'name': 'Second intermediate port', 'code': 'TEST-LEG-V2', 'kind': 'port', 'country_id': env.ref('base.tr').id},
        ])
        ports = voyage.origin_id | via1 | via2 | voyage.destination_id
        legs = env['mg.voyage.leg'].create([
            {'voyage_id': voyage.id, 'sequence': i * 10, 'origin_id': ports[i-1].id,
             'destination_id': ports[i].id, 'planned_start': f'2026-12-{9+i} 12:00:00',
             'planned_end': f'2026-12-{10+i} 12:00:00'}
            for i in range(1,4)
        ])
        buyer1, buyer2 = env['res.partner'].create([{'name': 'Synthetic Merchant 1'}, {'name': 'Synthetic Merchant 2'}])
        for buyer, first, last, overall_first, overall_last, weight in (
            (buyer1,0,2,0,3,30), (buyer2,1,3,1,3,40), (buyer1,2,3,2,3,20)
        ):
            sea_shipment = env['mg.shipment'].create({
                'partner_id': buyer.id, 'origin_id': ports[overall_first].id, 'destination_id': ports[overall_last].id,
            })
            env['mg.shipment.leg'].create({
                'shipment_id': sea_shipment.id, 'name': 'Explicit sea segment', 'mode': 'sea',
                'origin_id': ports[first].id, 'destination_id': ports[last].id,
            })
            env['mg.voyage.cargo'].create({
                'voyage_id': voyage.id, 'shipment_id': sea_shipment.id,
                'description': 'Native synthetic source', 'weight_tonnes': weight,
            })
        self.assertEqual(voyage.mg_leg_projection_status, 'mapped')
        self.assertEqual(voyage.mg_leg_projection_peak_t, 70)
        self.assertEqual(legs.mapped('mg_planned_leg_cargo_t'), [30,70,60])
        self.assertEqual(legs.mapped('mg_planned_leg_customers'), [1,2,2])
        self.assertEqual(env['account.move'].search_count([]), before)
        self.assertEqual(voyage.state, 'draft')
        return voyage

    def test_native_plan_reads_existing_allocations_without_posting(self):
        self._assert_native_projection()

    def test_itinerary_view_in_browser(self):
        if os.getenv('MG_JOURNEY_BROWSER') != '1':
            self.skipTest('Browser UI verification is enabled in the isolated profile.')
        voyage = self._assert_native_projection()
        original = ChromeBrowser._wait_code_ok
        def capture(browser, script, timeout, error_checker=None):
            value = original(browser, script, timeout, error_checker=error_checker)
            browser.take_screenshot(prefix='maritime_leg_projection_').result(timeout=15)
            return value
        self.browser_size = '1280,1000'
        actor = new_test_user(self.env, login="synthetic_marine_workspace", groups="mg_logistics_core.group_logistics_manager,mg_maritime_governance.group_maritime_operator,mg_maritime_security.group_fleet_wide")
        actor.sudo().lang = 'en_US'
        act = self.env.ref('mg_voyage.action_voyages')
        script = """
            (async()=>{
                const tab = [...document.querySelectorAll('.o_notebook .nav-link')]
                    .find(el=>el.textContent.trim()==='Legs');
                if(!tab) throw new Error('Legs tab missing');
                tab.click();
                for(let i=0;i<60 && !document.body.innerText.includes('Peak mapped load');i++){
                    await new Promise(resolve=>setTimeout(resolve,100));
                }
                const rows = [...document.querySelectorAll('td[name=mg_planned_leg_cargo_t]')];
                const values = rows.map(el=>Number(el.textContent.replace(/,/g,'')));
                if(values.join(',')!=='30,70,60') throw new Error('Unexpected voyage leg projection: '+values);
                await document.fonts.ready;
                console.log('test successful');
            })();
        """
        with patch.object(ChromeBrowser,'_wait_code_ok',capture):
            self.browser_js(f'/odoo/action-{act.id}/{voyage.id}',script,
                            ready='!!document.querySelector(".o_form_view .o_notebook")',
                            login=actor.login,timeout=35)
