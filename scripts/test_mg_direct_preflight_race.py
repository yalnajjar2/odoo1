"""Use only via Odoo shell in a disposable Community test database."""
from odoo import api
from odoo.exceptions import LockError, ValidationError
from odoo.addons.mg_direct_port_preflight.tests.test_preflight import TestDirectPortPreflight

assert env.cr.dbname.endswith('_direct_preflight_race')
fixture = TestDirectPortPreflight()
fixture.env, fixture.cr = env, env.cr
model, values, stock, transport, incoming, policy, _docs = fixture._fixture()
incoming.backorder_ids.action_cancel()
policy.review_enabled = True
first = model.create(values)
second = model.create(dict(values, reference='SYN-SECOND-9', quantity=9))
ids = (first.id, second.id, stock.id, transport.id)
registry = env.registry
env.cr.commit()


def record(cr, rid, uid):
    return api.Environment(cr, uid, {})['mg.direct.port.review'].browse(rid)


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    record(left, ids[0], ids[2]).action_stock_review()
    try:
        record(right, ids[1], ids[2]).action_stock_review()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Concurrent desk review bypassed the shipment source lock')
    left.commit()
print('DIRECT_DESK_REVIEWS_SERIALIZE_ON_DISCHARGE_SOURCE')
with registry.cursor() as cr:
    try:
        record(cr, ids[1], ids[2]).action_stock_review()
    except ValidationError as exc:
        assert 'exceeds discharged' in str(exc)
        cr.rollback()
    else:
        raise AssertionError('Fresh proposal exceeded the uncommitted warehouse balance')
with registry.cursor() as cr:
    first = record(cr, ids[0], ids[2])
    first.release_id._withdraw('Synthetic documentary withdrawal')
    try:
        record(cr, ids[0], ids[3]).action_transport_review()
    except ValidationError as exc:
        assert 'valid documentary release' in str(exc)
    else:
        raise AssertionError('Transport review relied on a withdrawn release')
    cr.rollback()
print('FRESH_OVERBOOKING_AND_WITHDRAWN_RELEASE_REFUSED')
