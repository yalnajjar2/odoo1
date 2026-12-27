from base64 import b64decode

from odoo.tests import HttpCase, new_test_user, tagged
from odoo.tools import file_open


@tagged('post_install', '-at_install')
class TestMajesticIdentity(HttpCase):
    def test_native_menu_icon_and_bilingual_header(self):
        self.env['res.lang']._activate_lang('ar_001')
        for name in ('mg_maritime_core', 'mg_maritime_dashboard'):
            self.env.ref('base.module_' + name)._update_translations(filter_lang='ar_001')
        menu = self.env.ref('mg_maritime_core.menu_maritime_root')
        original_company = self.env.company.name
        self.assertEqual(menu.with_context(lang='ar_001').name, 'ماجيستك جلوبال')
        self.assertEqual(menu.web_icon, 'mg_maritime_core,static/description/icon.png')
        with file_open('mg_maritime_core/static/description/icon.png', 'rb') as icon:
            self.assertEqual(b64decode(menu.web_icon_data), icon.read())
        action = self.env.ref('mg_maritime_dashboard.action_maritime_control_center')
        self.env.ref('mg_voyage.action_voyages').view_mode = 'list,graph,form'
        for lang, brand in (('ar_001', 'ماجيستك جلوبال'), ('en_US', 'Majestic Global')):
            user = new_test_user(self.env, login='mg_identity_' + lang,
                                 lang=lang, groups='mg_logistics_core.group_logistics_user')
            self.browser_js('/odoo/action-%s' % action.id, f"""
                (async () => {{
                    const title = document.querySelector('.o_mg_maritime_eyebrow span');
                    if (title.textContent.trim() !== {brand!r}) throw Error('Brand is not localized: ' + title.textContent);
                    const image = document.querySelector('.o_mg_maritime_mark img');
                    await image.decode();
                    if (!new URL(image.src).pathname.endsWith('/mg_maritime_dashboard/static/description/icon.svg')) throw Error('Wrong image');
                    const workspace = document.querySelector('.o_mg_maritime_workspace');
                    const dir = {("rtl" if lang == "ar_001" else "ltr")!r};
                    if (workspace.dir !== dir || getComputedStyle(workspace).direction !== dir) throw Error('Direction mismatch');
                    const cards = workspace.querySelectorAll('[data-metric]');
                    if (cards.length !== 5) throw Error('Metric count mismatch');
                    if (getComputedStyle(workspace.querySelector('h1')).color !== 'rgb(255, 255, 255)') throw Error('Hero title mismatch');
                    if (workspace.scrollWidth > workspace.clientWidth + 1) throw Error('Dashboard horizontal overflow');
                    const active = document.querySelector('.o_menu_brand');
                    if (active?.dataset.menuXmlid !== 'mg_maritime_core.menu_maritime_root') throw Error('Missing current app');
                    const trips = document.querySelector('[data-menu-xmlid="mg_maritime_core.menu_voyages"]');
                    if (!trips) throw Error('Voyages menu missing');
                    trips.click();
                    for (let i = 0; i < 100 && !document.querySelector('.o_switch_view'); i++) {{
                        await new Promise(resolve => setTimeout(resolve, 100));
                    }}
                    const views = [...document.querySelectorAll('.o_switch_view')];
                    if (!views.length || views.some(view => view.getAttribute('aria-label') !== view.dataset.tooltip)) {{
                        throw Error('View label not localized: ' + views.map(view => view.getAttribute('aria-label')));
                    }}
                    console.log('test successful');
                }})().catch(error => console.error(error));
            """, ready="Boolean(document.querySelector('.o_mg_maritime_eyebrow span'))", login=user.login)
        self.assertEqual(original_company, self.env.company.name)
