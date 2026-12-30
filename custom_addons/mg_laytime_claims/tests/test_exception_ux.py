from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestMaritimeExceptionUX(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env["res.lang"]._activate_lang("ar_001")
        cls.env["base.language.install"].create({"lang_ids": [(6, 0, cls.env["res.lang"].search([("code", "=", "ar_001")]).ids)]}).lang_install()

    def _arch(self, view, kind, lang):
        view = self.env.ref(view)
        model = self.env[view.model].with_context(lang=lang)
        return etree.fromstring(model.get_view(view.id, kind)['arch'].encode())

    def test_native_localization_and_source_labels(self):
        checks = (
            ('mg_general_cargo.cargo_survey_form', 'form', 'occurred_at',
             'Observed At', 'وقت المعاينة الفعلية'),
            ('mg_general_cargo.cargo_survey_form', 'form', 'recorded_at',
             'Entered In Odoo At', 'وقت الإدخال في أودو'),
            ('mg_general_cargo.cargo_survey_form', 'form', 'filed_at',
             'Officially Filed At', 'وقت إيداع المحضر'),
            ('mg_laytime_claims.case_list', 'list', 'demurrage_amount',
             'Estimated Demurrage', 'غرامة التأخير التقديرية'),
            ('mg_laytime_claims.claim_list', 'list', 'agreed_amount',
             'Approved Agreement Amount', 'مبلغ الاتفاق المعتمد'),
        )
        if self.env["ir.module.module"]._get("mg_general_cargo").state != "installed":
            checks = checks[3:]
        for xmlid, kind, field, en, ar in checks:
            for lang, label in (('en_US', en), ('ar_001', ar)):
                with self.subTest(view=xmlid, field=field, lang=lang):
                    arch = self._arch(xmlid, kind, lang)
                    self.assertIn(label, arch.xpath(f"//field[@name='{field}']/@string"))

    def test_search_uses_stored_fields_and_finance_tab_has_same_group(self):
        search = self._arch('mg_laytime_claims.claim_search', 'search', 'ar_001')
        self.assertEqual(search.xpath("//filter[@name='disputed']/@string"),
                         ['المطالبات محل النزاع'])
        self.assertEqual(search.xpath("//filter[@name='by_deadline']/@date"), ['time_bar_at'])
        self.assertEqual(search.xpath("//filter[@name='disputed']/@domain"),
                         ["[('stage','=','disputed')]"])
        raw_form = self.env.ref('mg_laytime_claims.claim_form').arch_db
        locale = etree.fromstring(raw_form.encode())
        self.assertEqual(locale.xpath("//page[.//field[@name='current_residual']]/@groups"),
                         ['mg_laytime_claims.group_claim_finance'])

    def test_eyebrow_headings_translate_with_native_markup(self):
        checks = (
            ('mg_laytime_claims.claim_form', 'Commercial claims · Majestic Global',
             'المطالبات التجارية · ماجيستك جلوبل'),
            ('mg_laytime_claims.case_form', 'Contractual laytime · Majestic Global',
             'مدة السماح التعاقدية · ماجيستك جلوبل'),
            ('mg_general_cargo.cargo_survey_form', 'Cargo survey and securing · Majestic Global',
             'معاينة الحمولة وتثبيتها · ماجيستك جلوبل'),
        )
        if self.env['ir.module.module']._get('mg_general_cargo').state != 'installed':
            checks = checks[:2]
        for xmlid, en, ar in checks:
            for lang, heading in (('en_US', en), ('ar_001', ar)):
                with self.subTest(view=xmlid, language=lang):
                    view = self._arch(xmlid, 'form', lang)
                    self.assertEqual(view.xpath('//span[@class="o_mg_cargo_eyebrow"]/text()'), [heading])
