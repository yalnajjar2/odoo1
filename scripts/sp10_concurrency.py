#!/usr/bin/env python3
"""Exercise real PostgreSQL snapshot races using ordinary Odoo actors."""
import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import secrets
import sys
from sp06_package import source_fingerprint

ROOT = Path(__file__).resolve().parents[1]

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--database', required=True)
    args = parser.parse_args()
    if not args.database.startswith(('mg_mms_sp09_test_', 'mg_mms_sp08_test_')):
        parser.error('Use a disposable mg_mms_sp09_test_* database.')
    sys.path.insert(0, str(ROOT))
    import odoo.init
    from odoo import api, Command, fields, SUPERUSER_ID
    from odoo.exceptions import LockError
    from odoo.modules.registry import Registry
    from odoo.tools import config
    from psycopg2.errors import SerializationFailure
    config.parse_config(['--addons-path', f'{ROOT}/addons,{ROOT}/custom_addons',
        '--data-dir', str(ROOT / '.runtime/odoo'), '--no-http',
        '--db_host', os.environ.get('MG_DB_HOST', '127.0.0.1'),
        '--db_port', os.environ.get('MG_DB_PORT', '55432'),
        '--db_user', os.environ.get('MG_DB_USER', 'mg_test'), '-d', args.database])
    registry = Registry(args.database)
    modules = ['mg_marine_pms']
    fingerprint = source_fingerprint(modules)
    result = {'passed': False, 'database': args.database, 'source_sha256_before': fingerprint,
              'started_at_utc': datetime.now(timezone.utc).isoformat(),
              'scope': 'اتصالات PostgreSQL مستقلة ومستخدم تشغيل عادي؛ لا حركات مخزون أو محاسبة.'}
    company_id = user_id = None
    def env(cr):
        return api.Environment(cr, user_id, {'allowed_company_ids': [company_id],
            'tracking_disable': True, 'no_reset_password': True})
    def pids(a, b):
        ids = [a._cnx.get_backend_pid(), b._cnx.get_backend_pid()]
        assert len(set(ids)) == 2
        return ids
    try:
        with registry.cursor() as cr:
            root = api.Environment(cr, SUPERUSER_ID, {'tracking_disable': True, 'no_reset_password': True})
            result['installed_custom_modules'] = sorted(root['ir.module.module'].search([('state', '=', 'installed'), ('name', 'in', modules)]).mapped('name'))
            token = secrets.token_hex(5)
            company = root['res.company'].create({'name': 'SP10 RACE TEST '+token, 'iap_enrich_auto_done': True})
            company_id = company.id
            root = root(context=dict(root.context, allowed_company_ids=company.ids))
            kind = root['mg.vessel.type'].create({'name': 'Synthetic type', 'company_id': company_id})
            ships = root['mg.vessel'].create([{'name': 'Synthetic '+s, 'code': token+s,
                'vessel_type_id': kind.id, 'company_id': company_id} for s in ('A','B')])
            ship_id = ships[0].id
            user = root['res.users'].create({'name': 'Synthetic pms operator', 'login': 'pms_race_'+token,
                'company_id': company_id, 'company_ids': [Command.set(company.ids)],
                'group_ids': [Command.set((root.ref('mg_logistics_core.group_logistics_manager') |
                    root.ref('maintenance.group_equipment_manager') | root.ref('mg_maritime_security.group_vessel_restricted')).ids)],
                'mg_allowed_vessel_ids': [Command.set(ships.ids)]})
            user_id = user.id
            assert not env(cr).su and not env(cr).user.has_group('base.group_system')
            team = root['maintenance.team'].create({'name': token, 'company_id': company_id})
            equipment = root['maintenance.equipment'].create({'name': token, 'company_id': company_id,
                'mg_vessel_id': ship_id, 'maintenance_team_id': team.id})
            done = root['maintenance.stage'].search([('done', '=', True)], limit=1)
            assert done
            request = root['maintenance.request'].create({'name': token, 'company_id': company_id,
                'equipment_id': equipment.id, 'maintenance_team_id': team.id, 'maintenance_type': 'preventive',
                'recurring_maintenance': True, 'schedule_date': fields.Datetime.now()})
            request.write({'mg_work': 'Service', 'mg_inspection': 'Checked', 'mg_materials': 'No parts', 'mg_no_parts': True})
            rid, stage = request.id, done.id
            cr.commit()

        def close(cursor):
            env(cursor)['maintenance.request'].browse(rid).write({'stage_id': stage})
            cursor.commit()

        with registry.cursor() as old, registry.cursor() as first:
            result['pids'] = pids(old, first)
            env(old)['maintenance.request'].browse(rid).read(['stage_id', 'mg_next_ids'])
            close(first)
            try:
                close(old)
            except (SerializationFailure, LockError) as exc:
                old.rollback()
                result['stale'] = type(exc).__name__
            else:
                raise AssertionError('Stale write committed')
        with registry.cursor() as fresh:
            close(fresh)
            rows = env(fresh)['maintenance.request'].search([('equipment_id', '=', equipment.id)])
            assert len(rows) == 2 and len(rows.filtered('mg_previous_id')) == 1
            result['successors_after_retry'] = 1
            env(fresh)['maintenance.equipment'].browse(equipment.id).write({
                'mg_hours': 250, 'mg_target_hours': 250})
            fresh.commit()

        def evaluate(cursor):
            action = env(cursor)['maintenance.equipment'].browse(equipment.id).action_mg_evaluate()
            cursor.commit()
            return action['domain'][0][2]

        with registry.cursor() as old, registry.cursor() as first:
            result['meter_pids'] = pids(old, first)
            env(old)['maintenance.equipment'].browse(equipment.id).read(['mg_hours'])
            expected = evaluate(first)
            try:
                evaluate(old)
            except (SerializationFailure, LockError) as exc:
                old.rollback()
                result['meter_stale'] = type(exc).__name__
            else:
                raise AssertionError('Stale meter evaluation committed')
        with registry.cursor() as fresh:
            actual = evaluate(fresh)
            assert actual == expected and len(actual) == 1
            assert env(fresh)['maintenance.request'].search_count([
                ('equipment_id', '=', equipment.id), ('mg_trigger_key', '!=', False)]) == 1
            result['meter_requests_after_retry'] = 1
        result['passed'] = True
    finally:
        if company_id:
            with registry.cursor() as cr:
                root = api.Environment(cr, SUPERUSER_ID, {'allowed_company_ids': [company_id], 'tracking_disable': True})
                if user_id:
                    root['res.users'].browse(user_id).active = False
                root['res.company'].browse(company_id).active = False
                assert not root['stock.move'].search_count([('company_id', '=', company_id)])
                result['cleanup'] = {'synthetic_company_and_user_archived': True, 'no_stock_moves': True}
                cr.commit()
        result['source_sha256_after'] = source_fingerprint(modules)
        assert result['source_sha256_after'] == fingerprint
        result['completed_at_utc'] = datetime.now(timezone.utc).isoformat()
        (ROOT / '.runtime/sp10-concurrency.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print('نجح اختبار تزامن الصيانة.' if result['passed'] else 'فشل التحقق؛ راجع الأدلة.')

if __name__ == '__main__':
    main()
