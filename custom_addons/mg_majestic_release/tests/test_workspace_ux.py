import json
from base64 import b64decode
from pathlib import Path
from unittest.mock import patch

from odoo.tests import HttpCase, tagged
from odoo.tools import config
from odoo.tests.common import ChromeBrowser
from odoo.addons.mg_voyage_control.tests.common import VoyageFixture


@tagged('post_install', '-at_install')
class TestVoyageWorkspaceUX(VoyageFixture, HttpCase):
    def test_bilingual_summary_and_native_navigation(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([
            ('state', '=', 'installed'), ('name', '=like', 'mg_%'),
        ])._update_translations(filter_lang='ar_001')
        voyage = self._voyage(with_cargo=False)
        self.assertFalse(voyage.actual_start)
        self.assertFalse(voyage.actual_end)
        action = self.env.ref('mg_voyage.action_voyages')
        original = ChromeBrowser._wait_ready
        for key, lang, direction, width, columns, title, empty in (
            ('desktop-ar', 'ar_001', 'rtl', 1440, 2, 'مساحة عمل الرحلة البحرية', 'لم يُسجّل بعد'),
            ('mobile-ar', 'ar_001', 'rtl', 390, 1, 'مساحة عمل الرحلة البحرية', 'لم يُسجّل بعد'),
            ('desktop-en', 'en_US', 'ltr', 1440, 2, 'Maritime voyage workspace', 'Not recorded'),
        ):
            with self.subTest(viewport=key):
                self.manager.lang = lang
                self.browser_size = f'{width},1050'

                def capture(browser, *args, **kwargs):
                    ready = original(browser, *args, **kwargs)
                    if ready:
                        target = config['screenshots']
                        if target:
                            browser._websocket_request('Runtime.evaluate', params={
                                'expression': '(async()=>{await document.fonts.ready; await new Promise(r=>setTimeout(r,350));return true})()',
                                'awaitPromise': True,
                            })
                            response = browser._websocket_request('Page.captureScreenshot', params={'format': 'png'})
                            images = Path(target, 'verified')
                            images.mkdir(parents=True, exist_ok=True)
                            (images / f'voyage-ux-{key}.png').write_bytes(b64decode(response['data']))
                    return ready

                expectations = json.dumps(dict(
                    direction=direction, width=width, columns=columns, title=title, empty=empty,
                ), ensure_ascii=False)
                script = """
                    (async () => {
                        const e = """ + expectations + """;
                        const root = document.querySelector('.o_mg_voyage_workspace');
                        const timeline = root.querySelector('.o_mg_voyage_stages');
                        const facts = root.querySelectorAll('[data-fact]');
                        if (getComputedStyle(root).direction !== e.direction)
                            throw Error('Wrong text direction: ' + getComputedStyle(root).direction);
                        if (root.querySelector('h3').textContent.trim() !== e.title) throw Error(root.innerText);
                        if (facts.length !== 8 || timeline.querySelectorAll('section').length !== 4)
                            throw Error('Incomplete summary or stage navigation');
                        const gaps = [...root.querySelectorAll('.o_mg_voyage_empty')];
                        if (gaps.length !== 2 || !gaps.every(n => n.textContent.trim() === e.empty))
                            throw Error('Missing or untranslated empty state');
                        if (getComputedStyle(timeline).gridTemplateColumns.split(/ +/).length !== e.columns)
                            throw Error('Unexpected stage layout at ' + e.width);
                        if (root.scrollWidth > root.clientWidth + 1) throw Error('Horizontal overflow');
                        const first = timeline.querySelector('button');
                        if (first.getBoundingClientRect().height < 43) throw Error('Small touch target');
                        first.focus();
                        if (document.activeElement !== first) throw Error('Keyboard focus did not enter the stage');
                        first.click();
                        for (let i = 0; i < 75 && !document.querySelector('.o_list_view'); i++)
                            await new Promise(resolve => setTimeout(resolve, 100));
                        if (!document.querySelector('.o_list_view') || document.querySelector('.o_mg_voyage_workspace'))
                            throw Error('Native source list was not opened');
                        console.log('test successful');
                    })().catch(error => console.error(error));
                """
                with patch.object(ChromeBrowser, '_wait_ready', capture):
                    self.browser_js(
                        f'/odoo/action-{action.id}/{voyage.id}', script,
                        ready=(
                            "(() => { const r=document.querySelector('.o_mg_voyage_workspace'); "
                            "if (!r?.querySelector('button')) return false; "
                            "r.scrollIntoView({block:'start'}); return true; })()"
                        ),
                        login=self.manager.login, timeout=60,
                    )

    def test_port_amounts_are_distinct_and_not_summed_across_currencies(self):
        from lxml import etree

        self.env['res.lang']._activate_lang('ar_001')
        self.env.ref('base.module_mg_majestic_release')._update_translations(filter_lang='ar_001')
        for suffix, model, label in (
            ('pda', 'mg.port.pda', 'إجمالي المبلغ التقديري'),
            ('fda', 'mg.port.fda', 'إجمالي المبلغ المطالب به'),
        ):
            for kind in ('list', 'form'):
                view = self.env.ref(f'mg_port_agency.{suffix}_{kind}')
                arch = self.env[model].with_context(lang='ar_001').get_view(view.id, kind)['arch']
                tree = etree.fromstring(arch.encode())
                xpath = '//list/field[@name="amount"]' if kind == 'list' else '//sheet/group/group/field[@name="amount"]'
                amount = tree.xpath(xpath)[0]
                self.assertEqual(amount.get('string'), label)
                if kind == 'list':
                    self.assertIsNone(amount.get('sum'))
                else:
                    self.assertEqual(amount.get('readonly'), '1')
                    self.assertTrue(tree.xpath('//header/button[@name="action_submit"]'))

    def test_finance_label_scope_when_optional_views_are_installed(self):
        models = ('mg.voyage.settlement.document', 'mg.voyage.financial.close')
        if not all(model in self.env for model in models):
            self.skipTest('Financial settlement and closure are optional in the installation profile.')
        self.env['res.lang']._activate_lang('ar_001')
        for name in ('mg_voyage_settlement_evidence', 'mg_voyage_financial_close'):
            self.env.ref('base.module_' + name)._update_translations(filter_lang='ar_001')
        checks = (
            ('mg_voyage_settlement_evidence.settlement_form', models[0],
             'Outstanding document balance', 'الرصيد المتبقي في المستند'),
            ('mg_voyage_financial_close.financial_close_form', models[1],
             'Approval validity', 'سريان الاعتماد'),
        )
        for view_id, model, en, ar in checks:
            v = self.env.ref(view_id)
            for locale, term in (('ar_001', ar), ('en_US', en)):
                with self.subTest(view=view_id, locale=locale):
                    source = self.env[model].with_context(lang=locale).get_view(v.id, 'form')['arch']
                    self.assertIn(term, source)
