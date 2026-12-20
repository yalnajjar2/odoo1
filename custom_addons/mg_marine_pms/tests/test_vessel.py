from datetime import timedelta

from odoo import fields
from odoo.exceptions import AccessError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install', 'mg_pms_worklist')
class TestNativeVesselWorklist(TransactionCase):

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        company = cls.env.company
        other = cls.env['res.company'].create({'name': 'PMS other company'})
        cls.vessel, cls.peer, cls.foreign = [
            cls.env['mg.vessel'].create({
                'name': code, 'code': code, 'company_id': c.id,
                'vessel_type_id': cls.env['mg.vessel.type'].create({'name': code, 'company_id': c.id}).id,
            }) for code, c in [('PMS-A', company), ('PMS-B', company), ('PMS-C', other)]
        ]

        def equipment(vessel, name, critical=False, active=True):
            return cls.env['maintenance.equipment'].create({
                'name': name, 'mg_vessel_id': vessel.id, 'company_id': vessel.company_id.id,
                'mg_critical': critical, 'active': active,
            })

        def request(record, name, date=None, done=False, archive=False):
            c = record.company_id.id
            return cls.env['maintenance.request'].create({
                'name': name, 'company_id': c, 'equipment_id': record.id,
                'maintenance_team_id': cls.env['maintenance.team'].create({'name': name, 'company_id': c}).id,
                'stage_id': cls.env['maintenance.stage'].create({'name': name, 'done': done}).id,
                'schedule_date': date, 'archive': archive,
            })

        past = fields.Datetime.now() - timedelta(days=4)
        future = fields.Datetime.now() + timedelta(days=4)
        engine = equipment(cls.vessel, 'engine', critical=True)
        generator = equipment(cls.vessel, 'generator')
        pump = equipment(cls.vessel, 'inactive pump', critical=True, active=False)
        cls.late = request(engine, 'late', past)
        cls.planned = request(generator, 'planned', future)
        cls.unscheduled = request(pump, 'unscheduled')
        request(engine, 'closed', past, done=True)
        request(engine, 'archived', past, archive=True)
        request(equipment(cls.peer, 'peer'), 'peer request', past)
        request(equipment(cls.foreign, 'foreign'), 'foreign request', past)

        cls.viewer = new_test_user(
            cls.env, login='pms_internal_viewer', context={'no_reset_password': True},
            groups='base.group_user,mg_logistics_core.group_logistics_user',
            company_id=company.id, company_ids=[(6, 0, [company.id])],
        )
        for record in (engine, generator, pump, cls.late, cls.planned, cls.unscheduled):
            record.message_subscribe(partner_ids=[cls.viewer.partner_id.id])
        cls.outsider = new_test_user(
            cls.env, login='pms_portal_viewer', groups='base.group_portal', context={'no_reset_password': True},
        )

    def test_rollups_match_native_drill_down(self):
        vessel = self.vessel.with_user(self.viewer)
        native = vessel.env['maintenance.request']
        for key, expected in [
            ('open', self.late | self.planned | self.unscheduled), ('overdue', self.late),
            ('critical', self.late | self.unscheduled),
        ]:
            action = getattr(vessel, 'action_mg_pms_' + key)()
            self.assertEqual(action['res_model'], 'maintenance.request')
            self.assertSetEqual(set(native.search(action['domain']).ids), set(expected.ids))
            self.assertEqual(vessel['mg_pms_' + key + '_count'], len(expected))

    def test_company_and_portal_are_not_exposed(self):
        with self.assertRaises(AccessError):
            self.foreign.with_user(self.viewer).action_mg_pms_open()
        with self.assertRaises(AccessError):
            self.vessel.with_user(self.outsider).action_mg_pms_open()

    def test_native_closure_updates_rollup(self):
        self.assertEqual(self.vessel.mg_pms_open_count, 3)
        self.late.stage_id = self.env['maintenance.stage'].create({'name': 'PMS finished', 'done': True})
        self.assertEqual(self.vessel.mg_pms_open_count, 2)
        self.assertEqual(self.vessel.mg_pms_overdue_count, 0)
        self.assertEqual(self.vessel.mg_pms_critical_count, 1)

    def test_native_rule_hides_unfollowed_request(self):
        native = self.env['maintenance.request']
        hidden = native.create({
            'name': 'Native restricted request', 'company_id': self.vessel.company_id.id,
            'equipment_id': self.late.equipment_id.id, 'maintenance_team_id': self.late.maintenance_team_id.id,
            'stage_id': self.late.stage_id.id,
        })
        vessel = self.vessel.with_user(self.viewer)
        visible = native.with_user(self.viewer).search(vessel.action_mg_pms_open()['domain'])
        self.assertEqual(vessel.mg_pms_open_count, 3)
        self.assertNotIn(hidden.id, visible.ids)

    def test_current_window_is_not_overdue(self):
        self.late.schedule_end = fields.Datetime.now() + timedelta(hours=1)
        self.assertEqual(self.vessel.mg_pms_open_count, 3)
        self.assertEqual(self.vessel.mg_pms_overdue_count, 0)

    def test_maritime_scope_when_installed(self):
        group = self.env.ref('mg_maritime_security.group_vessel_restricted', raise_if_not_found=False)
        if not group:
            self.skipTest('Requires the combined maritime security profile.')
        self.viewer.write({'group_ids': [(4, group.id)], 'mg_allowed_vessel_ids': [(6, 0, [self.vessel.id])]})
        self.assertEqual(self.vessel.with_user(self.viewer).mg_pms_open_count, 3)
        with self.assertRaises(AccessError):
            self.peer.with_user(self.viewer).action_mg_pms_open()

    def test_existing_native_request_same_id(self):
        request_id = self.env['ir.config_parameter'].get_param('mg_pms_test_legacy_request_id')
        if not request_id:
            self.skipTest('Requires a legacy request in the combined profile.')
        native = self.env['maintenance.request']
        legacy = native.search([('name', '=', 'PMS-LEGACY-REQUEST')])
        self.assertEqual(legacy.id, int(request_id))
        vessel = legacy.equipment_id.mg_vessel_id
        self.assertEqual(vessel.code, 'PMS-LEGACY')
        self.assertEqual(vessel.mg_pms_critical_count, 1)
        self.assertEqual(native.search(vessel.action_mg_pms_open()['domain']), legacy)
