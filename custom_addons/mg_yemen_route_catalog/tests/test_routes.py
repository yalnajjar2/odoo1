from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestYemenRouteCatalog(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.manager = new_test_user(
            cls.env, login='yemen_route_dual_manager',
            groups='mg_logistics_core.group_logistics_manager,mg_land_transport.group_transport_manager',
        )

    def test_configures_each_direction_once(self):
        e = self.env
        w = e['mg.yemen.route.setup'].with_user(self.manager).create({})
        self.assertFalse(e['mg.maritime.lane'].search([]))
        w.action_apply()
        road = e['mg.transport.route'].with_context(active_test=False)
        sea = e['mg.maritime.lane'].with_context(active_test=False)
        loc = e['mg.location'].with_context(active_test=False)
        y = [('company_id', '=', e.company.id)]
        measured = road.search(y)
        self.assertEqual(len(measured), 28)
        self.assertEqual(sea.search_count(y), 30)
        self.assertEqual(loc.search_count(y + [('code', 'like', 'MG-YE-')]), 38)
        self.assertEqual(len(measured.filtered(lambda x: x.origin_id.code == 'MG-YE-R-HUD')), 13)
        self.assertEqual(len(measured.filtered(lambda x: x.origin_id.code == 'MG-YE-R-ADN')), 15)
        self.assertEqual(len(sea.search(y).filtered(lambda x: x.specialized_terminal)), 6)
        self.assertNotEqual(measured.filtered(lambda x: x.destination_id.code == 'MG-YE-R-ADN-LOCAL').destination_id,
                            measured.filtered(lambda x: x.destination_id.code == 'MG-YE-R-ADN-LOCAL').origin_id)
        sample = measured[0]
        sample.distance_km = 32
        sample.active = False
        w.action_apply()
        self.assertEqual(road.search_count(y), 28)
        self.assertEqual(sea.search_count(y), 30)
        self.assertEqual(sample.distance_km, 32)
        self.assertFalse(sample.active)
        self.assertIn('58', w.result)

    def test_missing_transport_role_cannot_seed(self):
        e = self.env
        manager = new_test_user(e, login='yemen_route_logistics_only',
            groups='mg_logistics_core.group_logistics_manager')
        w = e['mg.yemen.route.setup'].with_user(manager).create({})
        with self.assertRaises(AccessError):
            w.action_apply()

    def test_reuses_existing_port_and_respects_company(self):
        e = self.env
        yemen = e['res.country'].search([('code', '=', 'YE')], limit=1)
        foreign_company = e['res.company'].create({'name': 'Isolated company'})
        shared = e['mg.location'].create({
            'name': 'ميناء عدن', 'code': 'LOCAL-ADN-PORT', 'kind': 'port', 'country_id': yemen.id,
            'company_id': e.company.id,
        })
        e['mg.location'].create({
            'name': 'ميناء عدن', 'code': 'FOREIGN-ADN-PORT', 'kind': 'port', 'country_id': yemen.id,
            'company_id': foreign_company.id,
        })
        e['mg.yemen.route.setup'].with_user(self.manager).create({}).action_apply()
        self.assertFalse(e['mg.location'].search([('code', '=', 'MG-YE-P-ADN')]))
        self.assertEqual(e['mg.maritime.lane'].search_count([('destination_id', '=', shared.id)]), 2)
        self.assertFalse(e['mg.maritime.lane'].search([('company_id', '=', foreign_company.id)]))
