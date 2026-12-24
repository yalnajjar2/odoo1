"""Run in Odoo shell, only on the disposable mg_crew_q_race database."""
import json
from datetime import timedelta
from queue import Queue
from threading import Thread

from psycopg2.errors import SerializationFailure

from odoo import Command, SUPERUSER_ID, api, fields
from odoo.exceptions import LockError, ValidationError
from odoo.tests import new_test_user


def main(registry):
    if registry.db_name != 'mg_crew_q_race':
        raise RuntimeError('Use a disposable database named mg_crew_q_race.')
    ref = 'SYNTHETIC-QUALIFICATION-RACE'
    with registry.cursor() as cr:
        root = api.Environment(cr, SUPERUSER_ID, {'no_reset_password': True})
        company = root.company
        employee = root['hr.employee'].create({
            'name': 'Synthetic review race employee', 'company_id': company.id,
        })
        actors = [
            new_test_user(root, login=f'sp12_qualification_race_{index}',
                          groups=f'hr.group_hr_user,mg_crew.group_qualification_{role}',
                          company_id=company.id, company_ids=[Command.set(company.ids)]).id
            for index, role in enumerate(('registrar', 'reviewer', 'reviewer'))
        ]
        company_id = company.id
        context = {'allowed_company_ids': [company_id], 'no_reset_password': True}
        recorder = api.Environment(cr, actors[0], context)
        today = fields.Date.today()
        record = recorder['mg.crew.qualification'].create({
            'company_id': company_id, 'employee_id': employee.id, 'name': 'Synthetic evidence',
            'issuer': 'Synthetic issuer', 'evidence_ref': ref,
            'valid_from': today, 'valid_until': today + timedelta(days=1),
        })
        record_id = record.id
        cr.commit()

    def review(cr, user):
        actor = api.Environment(cr, user, context)
        actor['mg.crew.qualification'].browse(record_id).action_review_evidence()

    outcomes = Queue()

    def contender():
        with registry.cursor() as cr:
            cr.execute('SELECT pg_backend_pid()')
            pid = cr.fetchone()[0]
            try:
                review(cr, actors[2])
                cr.commit()
                outcomes.put((pid, 'unexpected_review'))
            except (LockError, SerializationFailure):
                cr.rollback()
                outcomes.put((pid, 'locked'))
            except Exception as exc:
                cr.rollback()
                outcomes.put((pid, type(exc).__name__))

    with registry.cursor() as cr:
        cr.execute('SELECT pg_backend_pid()')
        first_pid = cr.fetchone()[0]
        review(cr, actors[1])
        worker = Thread(target=contender, daemon=True)
        worker.start()
        second_pid, outcome = outcomes.get(timeout=10)
        assert first_pid != second_pid and outcome == 'locked', (first_pid, second_pid, outcome)
        cr.commit()
    worker.join(timeout=10)

    with registry.cursor() as cr:
        try:
            review(cr, actors[2])
        except ValidationError:
            cr.rollback()
        else:
            raise AssertionError('A second review was accepted.')
        root = api.Environment(cr, SUPERUSER_ID, {})
        row = root['mg.crew.qualification'].browse(record_id)
        audits = root['mg.audit.event'].search_count([
            ('res_model', '=', row._name), ('res_id', '=', record_id), ('event', '=', 'crew_qualification_reviewed'),
        ])
        assert row.state == 'reviewed' and row.reviewer_id.id == actors[1] and audits == 1
        print(json.dumps({'separate_backends': True, 'second_session': outcome, 'retry': 'refused',
                          'review_audits': audits, 'fixture_id': record_id}))


main(env.registry)
