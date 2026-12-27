from lxml import etree

from odoo.tests import TransactionCase, tagged


@tagged('post_install', '-at_install')
class TestCargoMeasureUX(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.env['res.lang']._activate_lang('ar_001')
        cls.env.ref('base.module_mg_general_cargo')._update_translations(filter_lang='ar_001')

    def _load(self, ref, kind):
        view = self.env.ref('mg_general_cargo.' + ref)
        model = self.env[view.model].with_context(lang='ar_001')
        return etree.fromstring(model.get_view(view.id, kind)['arch'].encode())

    def test_distinct_native_measure_sources(self):
        for kind in ('graph', 'pivot'):
            shipments = self._load('cargo_shipment_' + kind, kind)
            plans = self._load('cargo_allocation_' + kind, kind)
            self.assertEqual(shipments.xpath('./field[@name="total_weight"]/@string'),
                             ['الوزن الإجمالي لبنود الشحنة (كغ)'])
            self.assertEqual(plans.xpath('./field[@name="weight_tonnes"]/@string'),
                             ['الوزن المخطط للتخصيص (طن)'])
            self.assertFalse(plans.xpath('./field[starts-with(@name, "loaded_") or '
                                         'starts-with(@name, "discharged_")]'))

    def test_actuals_remain_tally_values_in_operational_list(self):
        tree = self._load('cargo_allocation_list', 'list')
        self.assertEqual(tree.xpath('./field[@name="loaded_weight_tonnes"]/@string'),
                         ['الوزن المحمّل وفق محاضر العدّ المودعة (طن)'])
        self.assertEqual(tree.xpath('./field[@name="discharged_weight_tonnes"]/@string'),
                         ['الوزن المفرّغ وفق محاضر العدّ المودعة (طن)'])
        self.assertEqual(tree.xpath('./field[@name="has_filed_tally"]/@column_invisible'), ['1'])
        for field in ('loaded_weight_tonnes', 'discharged_weight_tonnes', 'onboard_weight_tonnes'):
            self.assertEqual(tree.xpath(f'./field[@name="{field}"]/@invisible'),
                             ['not has_filed_tally'])
        model = self.env['mg.voyage.cargo']
        self.assertEqual(model._fields['loaded_weight_tonnes'].compute, '_compute_tally_totals')
        self.assertFalse(model._fields['loaded_weight_tonnes'].store)
