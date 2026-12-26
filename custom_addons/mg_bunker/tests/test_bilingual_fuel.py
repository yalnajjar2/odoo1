from psycopg2.errors import UniqueViolation

from odoo.exceptions import ValidationError
from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestBilingualFuel(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['res.lang']._activate_lang('ar_001')
        cls.env.ref('base.module_mg_bunker')._update_translations(filter_lang='ar_001')
        vessel_type = cls.env['mg.vessel.type'].create({'name': 'Bilingual fuel test type'})
        cls.vessel = cls.env['mg.vessel'].create({
            'name': 'Bilingual fuel test vessel', 'code': 'BFT', 'vessel_type_id': vessel_type.id,
        })
        cls.kg = cls.env.ref('uom.product_uom_kgm')
        cls.product = cls.env['product.product'].create({
            'name': 'Bilingual fuel test product', 'uom_id': cls.kg.id,
        })

    def _tank_values(self, **extra):
        return dict({
            'name': 'Bilingual Fuel Tank', 'code': 'TEST-01', 'vessel_id': self.vessel.id,
            'product_id': self.product.id, 'uom_id': self.kg.id, 'capacity': 100,
            'specification_reference': 'TEST',
        }, **extra)

    def test_field_labels_are_localized(self):
        cases = (
            ('mg.bunker.tank', 'capacity', 'Approved Technical Capacity', 'السعة الفنية المعتمدة'),
            ('mg.bunker.reading', 'observed_at', 'Actual Observation Time', 'وقت القياس الفعلي'),
            ('mg.bunker.rob.wizard', 'variance', 'Measured Less Expected', 'المقاس ناقص المتوقع'),
            ('mg.bunker.consumption.rule', 'effective_at', 'Effective From', 'بدء النفاذ'),
            ('mg.bunker.stock.binding', 'location_id', 'Dedicated Inventory Location', 'موقع المخزون المخصص'),
            ('mg.bunker.stock.comparison', 'reason', 'Comparison Purpose', 'غرض المقارنة'),
            ('mg.bunker.comparison.wizard', 'binding_id', 'Tank Inventory Link', 'ربط الخزان بالمخزون'),
        )
        for model, field, english, arabic in cases:
            for lang, expected in (('en_US', english), ('ar_001', arabic)):
                with self.subTest(model=model, field=field, lang=lang):
                    metadata = self.env[model].with_context(lang=lang).fields_get([field], ['string'])
                    self.assertEqual(metadata[field]['string'], expected)

    def test_actual_validation_uses_the_user_language(self):
        for lang, message in (
            ('en_US', 'Tank capacity must be a finite positive value.'),
            ('ar_001', 'يجب أن تكون سعة الخزان قيمة موجبة محددة.'),
        ):
            with self.subTest(lang=lang):
                with self.assertRaisesRegex(ValidationError, message), self.cr.savepoint():
                    self.env['mg.bunker.tank'].with_context(lang=lang).create(self._tank_values(capacity=-1))

    def test_native_duplicate_error_uses_the_user_language(self):
        self.env['mg.bunker.tank'].create(self._tank_values())
        for lang, message in (
            ('en_US', 'This tank code is already used on the same vessel.'),
            ('ar_001', 'رمز الخزان مستخدم على السفينة نفسها.'),
        ):
            with self.subTest(lang=lang):
                tanks = self.env['mg.bunker.tank'].with_context(lang=lang)
                with self.assertRaises(UniqueViolation) as failure, self.cr.savepoint():
                    tanks.create(self._tank_values())
                self.assertEqual(tanks._sql_error_to_message(failure.exception), message)
