"""Run as stdin to Odoo shell against the disposable marine_race test DB only."""
from concurrent.futures import ThreadPoolExecutor
from queue import Queue
from time import monotonic, sleep

import psycopg2
from psycopg2.errors import UniqueViolation

from odoo import Command, api, fields
from odoo.exceptions import ValidationError
from odoo.tests import new_test_user


def verify(env):
    assert env.cr.dbname == 'marine_race', 'Use only the disposable marine_race database'
    env = api.Environment(env.cr, env.uid, dict(env.context, no_reset_password=True, tracking_disable=True), su=env.su)
    registry = env.registry
    company = env.company
    company_ids = [Command.set(company.ids)]
    stock_groups = 'mg_maritime_security.group_fleet_wide,purchase.group_purchase_user,stock.group_stock_manager'
    chooser = new_test_user(env, login='race_quality_buyer',
                            groups='mg_maritime_security.group_fleet_wide,mg_logistics_core.group_logistics_manager,purchase.group_purchase_manager',
                            company_id=company.id, company_ids=company_ids)
    inspectors = [new_test_user(env, login=f'race_quality_inspector_{n}', groups=stock_groups,
                                company_id=company.id, company_ids=company_ids).id for n in (1, 2)]
    kind = env['mg.vessel.type'].create({'name': 'Race cargo'})
    vessel = env['mg.vessel'].create({'name': 'Race synthetic vessel', 'code': 'QARACE', 'vessel_type_id': kind.id})
    port = env['mg.location'].create({'name': 'Race synthetic port', 'code': 'QARACE',
                                      'country_id': env.ref('base.tr').id})
    product = env['product.product'].create({'name': 'Race synthetic valve', 'is_storable': True})
    partner = env['res.partner'].create({'name': 'Race synthetic supplier'})
    req = env['mg.marine.requisition'].create({
        'name': 'QA receipt race', 'vessel_id': vessel.id, 'port_id': port.id,
        'product_id': product.id, 'quantity': 2, 'required_at': fields.Datetime.now(),
        'vendor_ids': [Command.set(partner.ids)],
    })
    req.action_quotes()
    po = req.order_ids
    po.order_line.write({'price_unit': 10, 'tax_ids': [Command.clear()]})
    po.mg_reason = 'QA synthetic award'
    po.with_user(chooser).action_mg_select()
    po.with_user(chooser).button_confirm()
    move = po.order_line.move_ids
    move.quantity = 2
    move.picked = True
    move._action_done()
    move_id = move.id
    env.cr.commit()
    vals = {'move_id': move_id, 'outcome': 'conforming', 'notes': 'QA synthetic inspection'}
    context = {'allowed_company_ids': company.ids}
    pids = Queue()

    def competitor():
        with registry.cursor() as cr:
            cr.execute('select pg_backend_pid()')
            pids.put(cr.fetchone()[0])
            review = api.Environment(cr, inspectors[1], context)['mg.marine.receipt.review']
            try:
                review.create(vals)
                cr.commit()
                return 'unexpected second success'
            except UniqueViolation as error:
                cr.rollback()
                return error.diag.constraint_name

    with ThreadPoolExecutor(max_workers=1) as pool, registry.cursor() as primary:
        primary.execute('select pg_backend_pid()')
        primary_pid = primary.fetchone()[0]
        record = api.Environment(primary, inspectors[0], context)['mg.marine.receipt.review'].create(vals)
        record_id = record.id
        future = pool.submit(competitor)
        pid = pids.get(timeout=10)
        assert pid != primary_pid
        conn = psycopg2.connect(dbname=env.cr.dbname, host='127.0.0.1', port=55493, user='mglab')
        conn.autocommit = True
        blocked = False
        try:
            with conn.cursor() as read:
                until = monotonic() + 10
                while monotonic() < until and not future.done():
                    read.execute('select %s = any(pg_blocking_pids(%s))', (primary_pid, pid))
                    if read.fetchone()[0]:
                        blocked = True
                        break
                    sleep(.05)
        finally:
            conn.close()
            primary.commit()
        assert blocked, 'Concurrent writer did not wait for the real uniqueness constraint'
        conflict = future.result(timeout=10)
        assert conflict and conflict.endswith('one_per_move'), conflict

    with registry.cursor() as cr:
        review = api.Environment(cr, inspectors[1], context)['mg.marine.receipt.review']
        assert review.search([('move_id', '=', move_id)]).ids == [record_id]
        try:
            review.create(vals)
        except ValidationError:
            pass
        else:
            raise AssertionError('The retry must not create another inspection')
    print('SP11_RECEIPT_REVIEW_RACE_OK: separate PostgreSQL backends; one surviving record; retry denied')


verify(env)  # noqa: F821 - the native Odoo shell provides env
