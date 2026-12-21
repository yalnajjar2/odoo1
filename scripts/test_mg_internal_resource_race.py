"""Odoo shell: live resource contention on an isolated Community test database."""
from odoo import api
from odoo.exceptions import LockError, ValidationError
from odoo.addons.mg_internal_trip_assignment.tests.test_assignment import TestReviewedInternalTripAssignment

assert env.cr.dbname.endswith('_resource_race')
fixture = TestReviewedInternalTripAssignment()
fixture.env, fixture.cr = env, env.cr
trip, _review = fixture._make_reviewed_assignment()
legacy = fixture._make_legacy_resource_contender(trip)
trip.company_id.sudo().mg_internal_assignment_enabled = True
tid, manager, editor = trip.id, trip.env.uid, legacy.env.uid
asset, driver = trip.vehicle_id.id, trip.driver_id.id
registry = env.registry
env.cr.commit()


def record(cr, uid, model, rid):
    return api.Environment(cr, uid, {})[model].browse(rid)


def requires_lock(cr, fn):
    try:
        fn()
    except LockError:
        cr.rollback()
    else:
        raise AssertionError('Concurrent operation unexpectedly bypassed resource lock')


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    record(left, editor, 'fleet.vehicle', asset).write({'mg_max_volume_m3': 21})
    requires_lock(right, record(right, manager, trip._name, tid).action_mg_assign_reviewed_internal)
    left.commit()
with registry.cursor() as cr:
    current = record(cr, manager, trip._name, tid)
    try:
        current.action_mg_assign_reviewed_internal()
    except ValidationError as exc:
        assert 'evidence changed' in str(exc)
        cr.rollback()
    else:
        raise AssertionError('An obsolete review accepted a changed resource')
with registry.cursor() as cr:
    record(cr, editor, 'fleet.vehicle', asset).write({'mg_max_volume_m3': 20})
    cr.commit()
print('RESOURCE_EDIT_LOCKS_ASSIGNMENT_AND_INVALIDATES_PREVIOUS_SNAPSHOT')

with registry.cursor() as left, registry.cursor() as right:
    assigned = record(left, manager, trip._name, tid)
    assigned.action_mg_assign_reviewed_internal()
    requires_lock(right, lambda: record(right, editor, 'fleet.vehicle', asset).write({'mg_max_volume_m3': 21}))
    left.commit()
print('ASSIGNMENT_LOCKS_AUTHORIZED_RESOURCE_EDIT')

with registry.cursor() as left, registry.cursor() as right:
    assigned = record(left, manager, trip._name, tid)
    action = assigned.action_mg_open_assignment_release()
    wizard = assigned.env[action['res_model']].browse(action['res_id'])
    wizard.reason = 'Synthetic concurrent release'
    wizard.action_release()
    requires_lock(right, lambda: record(right, editor, 'mg.transport.driver', driver).write({'license_number': 'SYN-REV'}))
    left.commit()
with registry.cursor() as cr:
    record(cr, editor, 'mg.transport.driver', driver).write({'license_number': 'SYN-REV'})
    record(cr, editor, 'fleet.vehicle', asset).write({'mg_max_volume_m3': 21})
    final = record(cr, manager, trip._name, tid)
    assert final.state == 'draft' and not final.actual_start
    assert final.mg_plan_picking_ids.state == 'done'
    assert final.mg_internal_trip_order_id.mg_internal_receiving_id.state != 'done'
    cr.rollback()
print('RELEASE_LOCKS_RESOURCE_EDIT_THEN_SAFE_CORRECTION_AVAILABLE')
