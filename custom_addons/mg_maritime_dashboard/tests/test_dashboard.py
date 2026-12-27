from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, tagged, new_test_user


@tagged('post_install', '-at_install')
class TestMaritimeDashboard(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env['res.company'].create({'name': 'MMS Dashboard Fixture Company'})
        cls.operator = new_test_user(cls.env, login='mms_dashboard_operator',
            groups='mg_logistics_core.group_logistics_user', company_id=cls.company.id,
            company_ids=[Command.set(cls.company.ids)])
        cls.other = cls.env['res.company'].create({'name': 'Dashboard Isolated Company'})
        cls.multi = new_test_user(cls.env, login='mms_dashboard_multi',
            groups='mg_logistics_core.group_logistics_user', company_id=cls.company.id,
            company_ids=[Command.set((cls.company | cls.other).ids)])
        cls.today = fields.Date.today()
        cls.vessel_type = cls.env['mg.vessel.type'].create({'name': 'Dashboard Test Type',
            'company_id': cls.company.id, 'block_critical_maintenance': False})
        cls.other_type = cls.env['mg.vessel.type'].with_company(cls.other).create({
            'name': 'Dashboard Other Type', 'company_id': cls.other.id,
            'block_critical_maintenance': False})
        cls.vessel = cls.env['mg.vessel'].create({'name': 'Dashboard Visible Vessel', 'code': 'MMS-DASH-A',
            'company_id': cls.company.id, 'vessel_type_id': cls.vessel_type.id, 'operational_state': 'available'})
        cls.hidden_vessel = cls.env['mg.vessel'].with_company(cls.other).create({
            'name': 'Dashboard Hidden Vessel', 'code': 'MMS-DASH-B', 'company_id': cls.other.id,
            'vessel_type_id': cls.other_type.id, 'operational_state': 'available'})
        cls.cert_type = cls.env['mg.marine.certificate.type'].create({'name': 'Dashboard Test Certificate',
            'code': 'MMS-DASH-CERT', 'company_id': cls.company.id})
        cls.env['mg.vessel.certificate'].create([
            {'vessel_id': cls.vessel.id, 'certificate_type_id': cls.cert_type.id, 'reference': 'MMS-DUE',
             'valid_from': cls.today - timedelta(days=1), 'valid_until': cls.today + timedelta(days=2),
             'company_id': cls.company.id},
            {'vessel_id': cls.vessel.id, 'certificate_type_id': cls.cert_type.id, 'reference': 'MMS-EXPIRED',
             'valid_from': cls.today - timedelta(days=3), 'valid_until': cls.today - timedelta(days=1),
             'company_id': cls.company.id},
        ])

    def _dashboard(self, user=None, companies=None):
        return self.env['mg.maritime.dashboard'].with_user(user or self.operator).with_context(
            allowed_company_ids=(companies or self.company).ids)

    def test_counts_and_drilldowns_use_same_scoped_sources(self):
        snapshot = self._dashboard().get_snapshot()
        self.assertEqual(snapshot['counts']['fleet'], 1)
        self.assertEqual(snapshot['counts']['available'], 1)
        self.assertEqual(snapshot['counts']['due'], 1)
        self.assertEqual(snapshot['counts']['expired'], 1)
        self.assertEqual(snapshot['availability_percent'], 100)
        for metric, count in snapshot['counts'].items():
            action = self._dashboard().get_drilldown_action(metric)
            self.assertEqual(action['views'], [(False, 'list'), (False, 'form')])
            actual = self.env[action['res_model']].with_user(self.operator).with_context(**action['context']).search_count(action['domain'])
            self.assertEqual(actual, count)

    def test_alert_horizon_is_company_specific(self):
        self.company.mg_certificate_alert_days = 0
        self.assertEqual(self._dashboard().get_snapshot()['counts']['due'], 0)
        with self.assertRaises(ValidationError):
            self.company.mg_certificate_alert_days = -1
        with self.assertRaises(AccessError):
            self.company.with_user(self.operator).write({'mg_certificate_alert_days': 15})

    def test_context_cannot_enable_unauthorized_company(self):
        with self.assertRaises(AccessError):
            self._dashboard(companies=self.company | self.other).get_snapshot()
        visible = self._dashboard(self.multi, self.company | self.other).get_snapshot()
        self.assertEqual(visible['counts']['fleet'], 2)
        self.assertEqual(len(visible['companies']), 2)

    def test_record_rules_are_applied_to_aggregates(self):
        self.env['ir.rule'].create({'name': 'Dashboard vessel record restriction',
            'model_id': self.env['ir.model']._get_id('mg.vessel'),
            'domain_force': "[('id', '!=', %s)]" % self.vessel.id})
        snapshot = self._dashboard().get_snapshot()
        self.assertEqual(snapshot['counts']['fleet'], 0)
        self.assertEqual(snapshot['counts']['due'], 0)
        self.assertEqual(snapshot['counts']['expired'], 0)
        self.assertIsNone(snapshot['availability_percent'])

    def test_dashboard_requires_operations_access_and_action_allowlist(self):
        ordinary = new_test_user(self.env, login='mms_dashboard_no_access', groups='base.group_user')
        with self.assertRaises(AccessError):
            self._dashboard(ordinary).get_snapshot()
        with self.assertRaises(AccessError):
            self._dashboard().get_configuration_action()
        with self.assertRaises(ValidationError):
            self._dashboard().get_drilldown_action('account.move')

    def test_expanded_kpis_follow_native_records_and_company_boundaries(self):
        now = fields.Datetime.now()
        company = self.company
        self.vessel.operational_state = 'maintenance'
        self.hidden_vessel.operational_state = 'operating'
        country = self.env.ref('base.my')
        locations = self.env['mg.location'].create([
            {'name': 'KPI Departure', 'code': 'KPI-D', 'kind': 'port', 'company_id': company.id, 'country_id': country.id},
            {'name': 'KPI Arrival', 'code': 'KPI-A', 'kind': 'port', 'company_id': company.id, 'country_id': country.id},
        ])
        voyages = []
        for label, days, state, departed in (
            ('late', -2, 'planned', False),
            ('next', 2, 'planned', False),
            ('ready', 3, 'ready', False),
            ('bound', 7, 'planned', False),
            ('paused', -4, 'suspended', True),
            ('already sailed', -6, 'planned', True),
        ):
            departure = now + timedelta(days=days)
            voyage = self.env['mg.voyage'].with_company(company).create({
                'name': label, 'company_id': company.id, 'vessel_id': self.vessel.id,
                'origin_id': locations[0].id, 'destination_id': locations[1].id,
                'planned_start': departure, 'planned_end': departure + timedelta(hours=8),
            })
            # Arrange controlled synthetic historical states to test reporting, not state-transition logic.
            voyage.flush_recordset()
            self.env.cr.execute(
                "UPDATE mg_voyage SET state=%s, actual_start=%s WHERE id=%s",
                (state, departure if departed else None, voyage.id),
            )
            voyage.invalidate_recordset(['state', 'actual_start'])
            voyages.append(voyage)
        self.env['mg.vessel.certificate'].create([
            {'vessel_id': self.vessel.id, 'certificate_type_id': self.cert_type.id,
             'reference': 'MMS-EDGE', 'valid_from': self.today - timedelta(days=1),
             'valid_until': self.today + timedelta(days=30), 'company_id': company.id},
            {'vessel_id': self.vessel.id, 'certificate_type_id': self.cert_type.id,
             'reference': 'MMS-BEYOND', 'valid_from': self.today - timedelta(days=1),
             'valid_until': self.today + timedelta(days=31), 'company_id': company.id},
        ])
        dashboard = self._dashboard()
        snapshot = dashboard.get_snapshot()['counts']
        expected = {
            'operating': 0, 'maintenance': 1, 'late_departures': 1, 'ready_departures': 1,
            'suspended': 1, 'executing': 1, 'due': 2, 'cert_outside_alert': 1,
        }
        for metric, value in expected.items():
            self.assertEqual(snapshot[metric], value, metric)
            action = dashboard.get_drilldown_action(metric)
            records = self.env[action['res_model']].with_user(self.operator).with_context(**action['context'])
            self.assertEqual(records.search_count(action['domain']), value, metric)
        model, domain = dashboard._dashboard_domains(now=now)['departures_week']
        week = self.env[model].with_user(self.operator).with_context(allowed_company_ids=company.ids).search(domain)
        self.assertEqual(set(week.ids), {voyages[1].id, voyages[2].id})
        self.assertEqual(self._dashboard(self.multi, company | self.other).get_snapshot()['counts']['operating'], 1)
        # Derived voyages and certificates must disappear when the source vessel is hidden by its record rule.
        self.env['ir.rule'].create({
            'name': 'Restrict KPI source vessel', 'model_id': self.env['ir.model']._get_id('mg.vessel'),
            'domain_force': "[('id', '!=', %s)]" % self.vessel.id,
        })
        hidden = dashboard.get_snapshot()['counts']
        for metric in ('late_departures', 'ready_departures', 'suspended', 'departures_week', 'cert_outside_alert'):
            self.assertEqual(hidden[metric], 0, metric)

    def test_company_filter_scopes_all_outputs_without_changing_odoo_context(self):
        dashboard = self._dashboard(self.multi, self.company | self.other)
        snapshot = dashboard.get_snapshot(self.other.id)
        self.assertEqual(snapshot['counts']['fleet'], 1)
        self.assertEqual(snapshot['counts']['expired'], 0)
        self.assertEqual(snapshot['attention']['expired'], [])
        self.assertEqual([company['id'] for company in snapshot['companies']], self.other.ids)
        self.assertEqual({company['id'] for company in snapshot['company_options']},
                         {self.company.id, self.other.id})
        action = dashboard.get_drilldown_action('fleet', self.other.id)
        records = self.env['mg.vessel'].with_user(self.multi).with_context(**action['context']).search(action['domain'])
        self.assertEqual(records, self.hidden_vessel)
        self.assertEqual(dashboard.get_snapshot()['counts']['fleet'], 2)
        for invalid in (self.other.id, str(self.company.id), True, []):
            with self.assertRaises(AccessError):
                self._dashboard().get_snapshot(invalid)
            with self.assertRaises(AccessError):
                self._dashboard().get_drilldown_action('fleet', invalid)

    def test_attention_rows_are_bounded_and_use_native_scope_and_order(self):
        certificate = self.env['mg.vessel.certificate']
        for day in range(3, 9):
            certificate.create({
                'vessel_id': self.vessel.id, 'certificate_type_id': self.cert_type.id,
                'reference': 'QUEUE-%02d' % day, 'valid_from': self.today - timedelta(days=1),
                'valid_until': self.today + timedelta(days=day), 'company_id': self.company.id,
            })
        dashboard = self._dashboard()
        snapshot = dashboard.get_snapshot()
        self.assertEqual(snapshot['counts']['due'], 7)
        action = dashboard.get_drilldown_action('due')
        allowed = certificate.with_user(self.operator).with_context(**action['context'])
        expected = allowed.search(action['domain'], order='valid_until, id', limit=4)
        self.assertEqual([row['id'] for row in snapshot['attention']['due']], expected.ids)
        self.assertEqual(len(snapshot['attention']['expired']), 1)
        self.assertEqual(snapshot['attention']['late_departures'], [])
