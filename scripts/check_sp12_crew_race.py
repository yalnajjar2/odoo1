"""Run via Odoo shell on the disposable mg_crew_clean test database only."""
import json
from queue import Queue
from threading import Thread
from time import monotonic, sleep

from psycopg2.errors import SerializationFailure

from odoo import api, Command, fields, SUPERUSER_ID
from odoo.exceptions import ValidationError
from odoo.tests import new_test_user


def check(registry):
    if registry.db_name != 'mg_crew_clean':
        raise RuntimeError('Use the disposable mg_crew_clean test database only.')
    day = fields.Date.today()
    with registry.cursor() as cr:
        system = api.Environment(cr, SUPERUSER_ID, {'no_reset_password': True})
        company = system.company
        vessel_type = system['mg.vessel.type'].create({'name': 'SP12 race type'})
        first, second = system['mg.vessel'].create([
            {'name': name, 'code': name, 'vessel_type_id': vessel_type.id}
            for name in ('SP12-RACE-A', 'SP12-RACE-B')
        ])
        rank = system['mg.reference.type'].create({'name': 'SP12 race rank', 'code': 'SP12-RACE-RANK',
                                                  'kind': 'rank', 'company_id': company.id})
        employee = system['hr.employee'].create({'name': 'SP12 race employee', 'company_id': company.id})
        values = {'rank_id': rank.id, 'employee_id': employee.id, 'company_id': company.id, 'date_start': day}
        group = ('mg_maritime_security.group_vessel_restricted,'
                 'mg_logistics_core.group_logistics_manager,hr.group_hr_user')
        actor_ids = [
            new_test_user(system, login=f'sp12_race_actor{index}', groups=group, company_id=company.id,
                          company_ids=[Command.set(company.ids)], mg_allowed_vessel_ids=[Command.set(vessel.ids)]).id
            for index, vessel in enumerate((first, second))
        ]
        vessel_ids, company_id = (first.id, second.id), company.id
        cr.commit()

    def schedule(cr, idx):
        context = {'allowed_company_ids': [company_id], 'no_reset_password': True}
        actor = api.Environment(cr, actor_ids[idx], context)
        return actor['mg.vessel.crew.assignment'].create(dict(values, vessel_id=vessel_ids[idx]))

    pids, results = Queue(), Queue()

    def contend():
        with registry.cursor() as cr:
            cr.execute('SELECT pg_backend_pid()')
            pids.put(cr.fetchone()[0])
            try:
                schedule(cr, 1)
                cr.commit()
                results.put('unexpected_commit')
            except SerializationFailure:
                cr.rollback()
                results.put('serialization')
            except ValidationError:
                cr.rollback()
                results.put('conflict')
            except Exception as exc:
                cr.rollback()
                results.put(type(exc).__name__)

    with registry.cursor() as cr:
        cr.execute('SELECT pg_backend_pid()')
        owner_pid = cr.fetchone()[0]
        schedule(cr, 0)
        contender = Thread(target=contend, daemon=True)
        contender.start()
        challenger_pid = pids.get(timeout=10)
        blocked = False
        deadline = monotonic() + 10
        with registry.cursor() as observer:
            while monotonic() < deadline:
                observer.execute('SELECT pg_blocking_pids(%s)', [challenger_pid])
                blocked = owner_pid in observer.fetchone()[0]
                if blocked or not contender.is_alive():
                    break
                sleep(0.05)
        cr.commit()

    contender.join(timeout=15)
    outcome = results.get(timeout=2)
    assert blocked and outcome in ('serialization', 'conflict'), (blocked, outcome)
    with registry.cursor() as cr:
        try:
            schedule(cr, 1)
        except ValidationError as exc:
            assert 'overlapping vessel assignment' in str(exc)
            cr.rollback()
        else:
            raise AssertionError('The retry must not allocate an overlapping crew member.')
        system = api.Environment(cr, SUPERUSER_ID, {})
        survivors = system['mg.vessel.crew.assignment'].search_count([('employee_id', '=', values['employee_id'])])
        assert survivors == 1, survivors
    print(json.dumps({'separate_backends': owner_pid != challenger_pid, 'waited_on_employee_lock': blocked,
                      'second_attempt': outcome, 'fresh_retry': 'rejected', 'surviving_assignments': survivors}))


check(env.registry)
