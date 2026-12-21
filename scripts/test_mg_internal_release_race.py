"""Live PostgreSQL contention probe; disposable test database only."""
from odoo import api
from odoo.exceptions import LockError
from odoo.addons.mg_internal_trip_assignment.tests.test_assignment import TestReviewedInternalTripAssignment

assert env.cr.dbname.endswith('_release_race')
fixture = TestReviewedInternalTripAssignment()
fixture.env, fixture.cr = env, env.cr
trip, review = fixture._make_reviewed_assignment()
legacy = fixture._make_legacy_resource_contender(trip)
trip.company_id.sudo().mg_internal_assignment_enabled = True
trip.action_mg_assign_reviewed_internal()
action = trip.action_mg_open_assignment_release()
wizard = trip.env[action['res_model']].browse(action['res_id'])
wizard.reason = 'Synthetic vehicle released before departure'
uid, wizard_id, trip_id, review_id = trip.env.uid, wizard.id, trip.id, review.id
legacy_uid, legacy_id, registry = legacy.env.uid, legacy.id, env.registry
env.cr.commit()


def records(cr, actor, model, record_id):
    return api.Environment(cr, actor, {})[model].browse(record_id)


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    records(left, uid, wizard._name, wizard_id).action_release()
    try:
        records(right, legacy_uid, legacy._name, legacy_id)._reserve_resources()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Uncommitted release must lock legacy resource contender')
    try:
        records(right, uid, wizard._name, wizard_id).action_release()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Concurrent repeat must wait for or retry the active release')
    left.commit()
print('RELEASE_LOCK_BLOCKS_LEGACY_AND_DUPLICATE')

with registry.cursor() as cr:
    records(cr, legacy_uid, legacy._name, legacy_id)._reserve_resources()
    released = records(cr, uid, trip._name, trip_id)
    assert released.state == 'draft' and not released.actual_start
    assert not released.mg_internal_assignment_review_id and not released.settlement_move_id
    assert released.mg_plan_picking_ids.state == 'done'
    assert released.mg_internal_trip_order_id.mg_internal_receiving_id.state != 'done'
    assert records(cr, uid, review._name, review_id).state == 'retired'
    cr.rollback()  # Probe availability only, not reuse resources in a real trip.
with registry.cursor() as cr:
    w = records(cr, uid, wizard._name, wizard_id)
    w.action_release()
    assert w.env['mg.internal.assignment.release'].search_count([('trip_id','=',trip_id)]) == 1
    cr.rollback()
print('FRESH_LEGACY_CAN_RESERVE_AND_RELEASE_REPLAY_IS_UNIQUE')
