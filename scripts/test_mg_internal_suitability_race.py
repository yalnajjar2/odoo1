"""Live PostgreSQL serialization and provenance gate. Disposable Community DB only."""
from odoo import api
from odoo.exceptions import LockError, ValidationError
from odoo.addons.mg_internal_route_suitability.tests.test_suitability import TestInternalRouteSuitability

assert env.cr.dbname.endswith('_suitability_race')
fixture = TestInternalRouteSuitability()
fixture.env, fixture.cr = env, env.cr
trip, custody, reviewer = fixture._route_fixture()
custody.with_user(reviewer).action_verify()
model = trip.env['mg.internal.route.suitability']
# Deliberate negative probe: a local field classification cannot promote mock map evidence.
record = model.create(dict(fixture._suitability_values(custody), evidence_class='field'))
action = trip.action_mg_open_assignment_release()
wizard = trip.env[action['res_model']].browse(action['res_id'])
wizard.reason = 'Synthetic release while local assessment is reviewed'
rid, reviewer_id, wid, manager_id = record.id, reviewer.id, wizard.id, trip.env.uid
registry = env.registry
env.cr.commit()


def get(cr, uid, model, rid):
    return api.Environment(cr, uid, {})[model].browse(rid)


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    assessment = get(left, reviewer_id, record._name, rid)
    assessment.action_verify()
    try:
        assessment._mg_require_operational_evidence()
    except ValidationError as exc:
        assert 'provenance' in str(exc)
    else:
        raise AssertionError('Route of unknown provenance passed the operational check')
    try:
        get(right, manager_id, wizard._name, wid).action_release()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Release bypassed an active local route assessment lock')
    left.commit()
print('LOCAL_REVIEW_LOCKS_RELEASE_AND_CANNOT_PROMOTE_MOCK')

with registry.cursor() as left, registry.cursor() as right:
    get(left, manager_id, wizard._name, wid).action_release()
    try:
        get(right, reviewer_id, record._name, rid).action_verify()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Assessment bypassed an active release lock')
    left.commit()
with registry.cursor() as cr:
    assessment = get(cr, reviewer_id, record._name, rid)
    assert assessment.state == 'verified'
    assert not assessment.trip_id.actual_start
    try:
        assessment.action_verify()
    except ValidationError:
        cr.rollback()
    else:
        raise AssertionError('Released trip accepted its historical route assessment')
print('RELEASE_LOCKS_AND_INVALIDATES_ROUTE_ASSESSMENT')
