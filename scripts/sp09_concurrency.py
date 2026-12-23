#!/usr/bin/env python3
"""Exercise real PostgreSQL snapshot races using ordinary Odoo actors."""
import argparse
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import secrets
import sys
from uuid import uuid4
from sp06_package import source_fingerprint
from sp06_preservation import closure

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
    from odoo.exceptions import UserError, LockError
    from odoo.modules.registry import Registry
    from odoo.tools import config
    from psycopg2 import IntegrityError
    from psycopg2.errors import SerializationFailure
    config.parse_config(['--addons-path', f'{ROOT}/addons,{ROOT}/custom_addons',
        '--data-dir', str(ROOT / '.runtime/odoo'), '--no-http',
        '--db_host', os.environ.get('MG_DB_HOST', '127.0.0.1'),
        '--db_port', os.environ.get('MG_DB_PORT', '55432'),
        '--db_user', os.environ.get('MG_DB_USER', 'mg_test'), '-d', args.database])
    registry = Registry(args.database)
    modules = sorted(set(closure(ROOT / 'custom_addons')) | {'mg_bunker'})
    fingerprint = source_fingerprint(modules)
    result = {'passed': False, 'database': args.database, 'source_sha256_before': fingerprint, 'races': {},
              'started_at_utc': datetime.now(timezone.utc).isoformat(),
              'scope': 'اتصالات PostgreSQL مستقلة ومستخدم تشغيل عادي؛ لا حركات مخزون أو محاسبة.'}
    company_id = user_id = None
    def env(cr):
        return api.Environment(cr, user_id, {'allowed_company_ids': [company_id],
            'tracking_disable': True, 'no_reset_password': True})
    def payload(**extra):
        return dict({'tank_id': tank_id, 'client_reference': str(uuid4()),
            'quantity': 10, 'observed_at': fields.Datetime.now()}, **extra)
    def pids(a, b):
        ids = [a._cnx.get_backend_pid(), b._cnx.get_backend_pid()]
        assert len(set(ids)) == 2
        return ids
    def loses(cr, action):
        try:
            action()
            cr.commit()  # Flush stored related company before asserting SQL uniqueness.
        except (SerializationFailure, IntegrityError, LockError) as error:
            cr.rollback()
            return type(error).__name__
        raise AssertionError('Stale competing transaction unexpectedly committed.')
    def denied(cr, action):
        try:
            action()
        except UserError as error:
            cr.rollback()
            return type(error).__name__
        raise AssertionError('Fresh transaction ignored committed source identity.')
    try:
        with registry.cursor() as cr:
            root = api.Environment(cr, SUPERUSER_ID, {'tracking_disable': True, 'no_reset_password': True})
            result['installed_custom_modules'] = sorted(root['ir.module.module'].search([('state', '=', 'installed'), ('name', 'in', modules)]).mapped('name'))
            token = secrets.token_hex(5)
            company = root['res.company'].create({'name': 'SP09 RACE TEST '+token, 'iap_enrich_auto_done': True})
            company_id = company.id
            root = root(context=dict(root.context, allowed_company_ids=company.ids))
            kind = root['mg.vessel.type'].create({'name': 'Synthetic type', 'company_id': company_id})
            ships = root['mg.vessel'].create([{'name': 'Synthetic '+s, 'code': token+s,
                'vessel_type_id': kind.id, 'company_id': company_id} for s in ('A','B')])
            ship_id, other_id = ships.ids
            user = root['res.users'].create({'name': 'Synthetic bunker operator', 'login': 'bunker_race_'+token,
                'company_id': company_id, 'company_ids': [Command.set(company.ids)],
                'group_ids': [Command.set((root.ref('mg_logistics_core.group_logistics_manager') |
                    root.ref('mg_maritime_security.group_vessel_restricted')).ids)],
                'mg_allowed_vessel_ids': [Command.set(ships.ids)]})
            user_id = user.id
            assert not env(cr).su and not env(cr).user.has_group('base.group_system')
            product = root['product.product'].create({'name': 'Synthetic test fuel', 'uom_id': root.ref('uom.product_uom_kgm').id})
            tank = root['mg.bunker.tank'].create({'name': 'Synthetic tank', 'code': token,
                'vessel_id': ship_id, 'product_id': product.id, 'capacity': 100,
                'uom_id': product.uom_id.id, 'specification_reference': 'Synthetic test drawing'})
            tank_id = tank.id
            port = root['mg.location'].create({'name': 'Synthetic port', 'code': token,
                'kind': 'port', 'country_id': root.ref('base.my').id, 'company_id': company_id})
            voyages = env(cr)['mg.voyage'].create([{'vessel_id': ship_id, 'origin_id': port.id,
                'destination_id': port.id, 'planned_start': fields.Datetime.now(),
                'planned_end': fields.Datetime.now()+timedelta(days=1)} for _ in range(2)])
            anchor, changed = voyages.ids
            original = env(cr)['mg.bunker.reading'].create(payload())
            original_id = original.id
            cr.commit()

        values = payload(voyage_id=anchor)
        with registry.cursor() as first, registry.cursor() as second:
            backends = pids(first, second)
            old = env(second)['mg.voyage'].browse(anchor)
            old.read(['vessel_id', 'mg_bunker_capture_revision'])
            env(first)['mg.bunker.reading'].capture(values); first.commit()
            conflict = loses(second, lambda: old.write({'vessel_id': other_id}))
        with registry.cursor() as cr:
            retry = denied(cr, lambda: env(cr)['mg.voyage'].browse(anchor).write({'vessel_id': other_id}))
        result['races']['capture_before_rebind'] = dict(passed=True, backend_pids=backends, stale=conflict, fresh=retry)

        values = payload(voyage_id=changed)
        with registry.cursor() as first, registry.cursor() as second:
            backends = pids(first, second)
            old_env = env(second)
            old_env['mg.voyage'].browse(changed).read(['vessel_id', 'mg_bunker_capture_revision'])
            env(first)['mg.voyage'].browse(changed).write({'vessel_id': other_id}); first.commit()
            conflict = loses(second, lambda: old_env['mg.bunker.reading'].capture(values))
        with registry.cursor() as cr:
            retry = denied(cr, lambda: env(cr)['mg.bunker.reading'].capture(values))
        result['races']['rebind_before_capture'] = dict(passed=True, backend_pids=backends, stale=conflict, fresh=retry)

        values = payload()
        with registry.cursor() as first, registry.cursor() as second:
            backends = pids(first, second)
            old_env = env(second)
            old_env['mg.bunker.reading'].search_count([])
            receipt_id = env(first)['mg.bunker.reading'].capture(values); first.commit()
            conflict = loses(second, lambda: old_env['mg.bunker.reading'].capture(values))
        with registry.cursor() as cr:
            model = env(cr)['mg.bunker.reading']
            assert model.capture(values) == receipt_id
            assert model.search_count([('client_reference', '=', values['client_reference'])]) == 1
        result['races']['duplicate_uuid'] = dict(passed=True, backend_pids=backends, stale=conflict, fresh_reuses_original=True)

        one = payload(correction_of_id=original_id, correction_reason='First synthetic correction')
        two = payload(correction_of_id=original_id, correction_reason='Competing synthetic correction')
        with registry.cursor() as first, registry.cursor() as second:
            backends = pids(first, second)
            old_env = env(second)
            old_env['mg.bunker.reading'].browse(original_id).read(['quantity'])
            env(first)['mg.bunker.reading'].capture(one); first.commit()
            conflict = loses(second, lambda: old_env['mg.bunker.reading'].capture(two))
        with registry.cursor() as cr:
            model = env(cr)['mg.bunker.reading']
            assert model.search_count([('correction_of_id', '=', original_id)]) == 1
            assert model.browse(original_id).quantity == 10
        result['races']['correction_fork'] = dict(passed=True, backend_pids=backends, stale=conflict, original_preserved=True)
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
        (ROOT / '.runtime/sp09-concurrency.json').write_text(json.dumps(result, ensure_ascii=False, indent=2)+'\n')
    print('اجتازت اختبارات التزامن الأربعة.' if result['passed'] else 'فشل التحقق؛ راجع الأدلة.')

if __name__ == '__main__':
    main()
