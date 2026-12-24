"""Run via Odoo shell only on a disposable database named mg_sp13_safety_race."""
import json
from queue import Queue
from threading import Thread

from psycopg2.errors import SerializationFailure

from odoo import Command, SUPERUSER_ID, api, fields
from odoo.exceptions import LockError
from odoo.tests import new_test_user


def main(registry):
    if registry.db_name != 'mg_sp13_safety_race':
        raise RuntimeError('Use the disposable mg_sp13_safety_race database.')
    with registry.cursor() as cr:
        root = api.Environment(cr, SUPERUSER_ID, {'no_reset_password': True})
        company = root.company
        kind = root['mg.vessel.type'].create({'name': 'Synthetic SP13 vessel type'})
        vessel = root['mg.vessel'].create({
            'name': 'Synthetic SP13 vessel', 'code': 'SP13-SYNTHETIC', 'vessel_type_id': kind.id,
        })
        actors = [
            new_test_user(root, login=f'sp13_race_{index}',
                          groups=f'mg_logistics_core.group_logistics_user,mg_marine_safety.group_safety_{role}',
                          company_id=company.id, company_ids=[Command.set(company.ids)]).id
            for index, role in enumerate(('reporter', 'reviewer', 'reviewer'))
        ]
        context = {'allowed_company_ids': company.ids}
        reporter = api.Environment(cr, actors[0], context)
        event = reporter['mg.marine.safety.event'].create({
            'company_id': company.id, 'vessel_id': vessel.id, 'name': 'Synthetic near miss',
            'event_kind': 'near_miss', 'occurred_at': fields.Datetime.now(), 'observation': 'Synthetic facts only.',
        })
        record_id = event.id
        cr.commit()

    def acknowledge(cr, actor):
        return api.Environment(cr, actor, context)['mg.marine.safety.event'].browse(record_id).action_acknowledge()

    outcomes = Queue()

    def contend():
        with registry.cursor() as cr:
            cr.execute('SELECT pg_backend_pid()')
            pid = cr.fetchone()[0]
            try:
                acknowledge(cr, actors[2])
                cr.commit()
                outcomes.put((pid, 'unexpected_success'))
            except (LockError, SerializationFailure):
                cr.rollback()
                outcomes.put((pid, 'locked'))
            except Exception as exc:
                cr.rollback()
                outcomes.put((pid, type(exc).__name__))

    with registry.cursor() as cr:
        cr.execute('SELECT pg_backend_pid()')
        first_pid = cr.fetchone()[0]
        assert acknowledge(cr, actors[1])
        worker = Thread(target=contend, daemon=True)
        worker.start()
        other_pid, outcome = outcomes.get(timeout=10)
        assert other_pid != first_pid and outcome == 'locked', (first_pid, other_pid, outcome)
        cr.commit()
    worker.join(timeout=10)

    with registry.cursor() as cr:
        assert acknowledge(cr, actors[2])
        root = api.Environment(cr, SUPERUSER_ID, {})
        row = root['mg.marine.safety.event'].browse(record_id)
        audits = root['mg.audit.event'].search_count([
            ('res_model', '=', row._name), ('res_id', '=', record_id),
            ('event', '=', 'marine_safety_event_acknowledged'),
        ])
        assert row.state == 'acknowledged' and row.acknowledged_by_id.id == actors[1] and audits == 1
        print(json.dumps({'separate_backends': True, 'second_session': outcome,
                          'retry': 'idempotent', 'acknowledgement_events': audits}))


main(env.registry)
