"""Odoo shell, disposable Community database only. Separate PostgreSQL sessions."""
from odoo import api
from odoo.exceptions import LockError, ValidationError
from odoo.addons.mg_internal_custody.tests.test_custody import TestInternalCustody

assert env.cr.dbname.endswith('_custody_race')
fixture = TestInternalCustody()
fixture.env, fixture.cr = env, env.cr
trip, review = fixture._fixture()
custody = trip.env['mg.internal.loading.custody'].create(fixture._observation(trip))
action = trip.action_mg_open_assignment_release()
wizard = trip.env[action['res_model']].browse(action['res_id'])
wizard.reason = 'Synthetic custody and release contention'
try:
    with env.cr.savepoint():
        trip.mg_internal_trip_order_id.mg_internal_destination_id.partner_id.sudo().street = 'Synthetic corrected destination'
        custody.with_user(review.reviewed_by).action_verify()
except ValidationError as exc:
    assert 'no longer current' in str(exc)
else:
    raise AssertionError('Changed destination address did not invalidate custody')
print('CHANGED_NATIVE_DESTINATION_REJECTS_CUSTODY')
cid, reviewer_id, wid, manager_id = custody.id, review.reviewed_by.id, wizard.id, trip.env.uid
registry = env.registry
env.cr.commit()


def record(cr, uid, model, rid):
    return api.Environment(cr, uid, {})[model].browse(rid)


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    record(left, reviewer_id, custody._name, cid).action_verify()
    try:
        record(right, manager_id, wizard._name, wid).action_release()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Concurrent release bypassed custody locks')
    left.commit()
print('CUSTODY_CHECK_SERIALIZES_AGAINST_RELEASE')

with registry.cursor() as left, registry.cursor() as right:
    record(left, manager_id, wizard._name, wid).action_release()
    try:
        record(right, reviewer_id, custody._name, cid).action_verify()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Concurrent custody request bypassed release locks')
    left.commit()
with registry.cursor() as cr:
    evidence = record(cr, reviewer_id, custody._name, cid)
    assert evidence.state == 'verified' and not evidence.trip_id.actual_start
    assert evidence.trip_id.state == 'draft'
    try:
        evidence.action_verify()
    except ValidationError:
        cr.rollback()
    else:
        raise AssertionError('Released assignment evidence was reusable')
print('RELEASE_LOCKS_AND_INVALIDATES_CUSTODY')
