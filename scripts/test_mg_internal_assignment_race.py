"""Two PostgreSQL sessions on a disposable community test clone only."""
from odoo import api
from odoo.exceptions import LockError, UserError
from odoo.addons.mg_internal_trip_assignment.tests.test_assignment import TestReviewedInternalTripAssignment

assert env.cr.dbname.endswith('_assignment_race'), 'Use a disposable test database only'
fixture = TestReviewedInternalTripAssignment()
fixture.env, fixture.cr = env, env.cr
trip, _review = fixture._make_reviewed_assignment()
legacy = fixture._make_legacy_resource_contender(trip)
trip.company_id.sudo().mg_internal_assignment_enabled = True
native_id, native_uid = trip.id, trip.env.uid
legacy_id, legacy_uid = legacy.id, legacy.env.uid
registry = env.registry
env.cr.commit()


def actor_trip(cr, uid, trip_id):
    return api.Environment(cr, uid, {})['mg.transport.trip'].browse(trip_id)


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    actor_trip(left, legacy_uid, legacy_id)._reserve_resources()
    try:
        actor_trip(right, native_uid, native_id).action_mg_assign_reviewed_internal()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('An existing legacy resource lock must block the new allocator')
    left.rollback()
print('LEGACY_RESOURCE_LOCK_BLOCKS_INTERNAL_ASSIGNMENT')

with registry.cursor() as left, registry.cursor() as right:
    first = actor_trip(left, native_uid, native_id)
    second = actor_trip(right, legacy_uid, legacy_id)
    assert not second.search([('id', '=', native_id)])
    first.action_mg_assign_reviewed_internal()
    try:
        second.action_assign()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('A validated internal assignment must lock shared resources')
    left.commit()
print('INTERNAL_RESOURCE_LOCK_BLOCKS_LEGACY_ASSIGNMENT')

with registry.cursor() as cr:
    second = actor_trip(cr, legacy_uid, legacy_id)
    try:
        second.action_assign()
    except UserError as exc:
        assert 'already assigned' in str(exc)
        cr.rollback()
    else:
        raise AssertionError('Retry must not assign a resource occupied by a hidden trip')
with registry.cursor() as cr:
    winner = actor_trip(cr, native_uid, native_id)
    other = actor_trip(cr, legacy_uid, legacy_id)
    assert winner.state == 'assigned' and other.state == 'draft'
    assert not winner.actual_start and winner.mg_internal_assignment_review_id
    assert winner.mg_plan_picking_ids.state == 'done'
    assert winner.mg_internal_trip_order_id.mg_internal_receiving_id.state != 'done'
print('FRESH_RETRY_DENIED_ONE_ASSIGNMENT_NO_DEPARTURE')
