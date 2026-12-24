"""Run via Odoo shell, only on the disposable mg_wr_race database."""
import json
from datetime import datetime, timedelta
from queue import Queue
from threading import Thread
from time import monotonic, sleep

from psycopg2.errors import ExclusionViolation, SerializationFailure

from odoo import Command, SUPERUSER_ID, api
from odoo.tests import new_test_user


def main(registry):
    if registry.db_name != 'mg_wr_race':
        raise RuntimeError('Use a disposable database named mg_wr_race.')
    employee_name = 'Synthetic concurrent work-rest employee'
    with registry.cursor() as cr:
        root = api.Environment(cr, SUPERUSER_ID, {'no_reset_password': True})
        company = root.company
        employee = root['hr.employee'].create({'name': employee_name, 'company_id': company.id})
        groups = 'hr.group_hr_user,mg_crew_work_rest.group_work_rest_registrar'
        actor_ids = [
            new_test_user(root, login=f'wr_race_actor_{idx}', groups=groups,
                          company_id=company.id, company_ids=[Command.set(company.ids)]).id
            for idx in (1, 2)
        ]
        context = {'allowed_company_ids': company.ids, 'no_reset_password': True}
        values = {'employee_id': employee.id, 'company_id': company.id}
        cr.commit()

    start = datetime(2026, 3, 4, 22, 30)
    finish = start + timedelta(hours=4, minutes=30)

    def schedule(cr, idx):
        actor = api.Environment(cr, actor_ids[idx], context)
        if idx == 0:
            return actor['mg.crew.work.rest'].create(dict(values, kind='work', start_at=start, end_at=finish))
        return actor['mg.crew.work.rest'].create(dict(
            values, kind='rest', start_at=finish - timedelta(minutes=30), end_at=finish + timedelta(hours=3),
        ))

    pids, outcomes = Queue(), Queue()

    def challenger():
        with registry.cursor() as cr:
            cr.execute('SELECT pg_backend_pid()')
            pids.put(cr.fetchone()[0])
            try:
                schedule(cr, 1)
                cr.commit()
                outcomes.put('unexpected_commit')
            except ExclusionViolation:
                cr.rollback()
                outcomes.put('overlap_rejected')
            except SerializationFailure:
                cr.rollback()
                outcomes.put('serialization')
            except Exception as exc:
                cr.rollback()
                outcomes.put(type(exc).__name__)

    with registry.cursor() as cr:
        cr.execute('SELECT pg_backend_pid()')
        first_pid = cr.fetchone()[0]
        record_id = schedule(cr, 0).id
        thread = Thread(target=challenger, daemon=True)
        thread.start()
        second_pid = pids.get(timeout=10)
        blocked = False
        stop = monotonic() + 10
        with registry.cursor() as observer:
            while monotonic() < stop:
                observer.execute('SELECT pg_blocking_pids(%s)', [second_pid])
                blocked = first_pid in observer.fetchone()[0]
                if blocked or not thread.is_alive():
                    break
                sleep(0.05)
        cr.commit()
    thread.join(timeout=15)
    outcome = outcomes.get(timeout=2)
    assert first_pid != second_pid and blocked and outcome in ('overlap_rejected', 'serialization')

    with registry.cursor() as cr:
        try:
            schedule(cr, 1)
        except ExclusionViolation:
            cr.rollback()
        else:
            raise AssertionError('Overlapping retry succeeded.')
        root = api.Environment(cr, SUPERUSER_ID, {})
        rows = root['mg.crew.work.rest'].search([('employee_id', '=', values['employee_id'])])
        events = root['mg.audit.event'].search_count([('res_model', '=', rows._name),
                                                     ('res_id', '=', record_id),
                                                     ('event', '=', 'crew_work_rest_recorded')])
        assert rows.ids == [record_id] and rows.duration_hours == 4.5 and events == 1
        print(json.dumps({'separate_backends': True, 'waited_on_exclusion_constraint': blocked,
                          'second_session': outcome, 'fresh_retry': 'overlap_rejected',
                          'surviving_intervals': len(rows), 'record_audits': events, 'fixture_id': record_id}))


main(env.registry)
