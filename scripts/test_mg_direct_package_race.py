"""Odoo shell: isolated Community PostgreSQL fixture only."""
from odoo import api
from odoo.exceptions import LockError, ValidationError
from odoo.addons.mg_direct_package_evidence.tests.test_package import TestDirectPackageEvidence

assert env.cr.dbname.endswith('_direct_package_race')
fixture = TestDirectPackageEvidence()
fixture.env, fixture.cr = env, env.cr
request, reviewer, _transport, _incoming, _values = fixture._packing_fixture()
first = fixture._bundle(request, 'SYN-QUAY-01', 18, 18125)
second = fixture._bundle(request, 'syn-quay-01', 9, 9100)
op_id, reviewer_id, request_id = request.env.uid, reviewer.id, request.id
registry = env.registry
env.cr.commit()


def evidence(cr, uid):
    return api.Environment(cr, uid, {})['mg.direct.package.evidence']


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    row = evidence(left, op_id).create(first)
    row_id = row.id
    try:
        evidence(right, op_id).create(second)
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Two sessions recorded the same package against one shipment')
    left.commit()
print('SOURCE_LOCK_SERIALIZES_PACKAGE_CAPTURE')

with registry.cursor() as cr:
    try:
        evidence(cr, op_id).create(second)
    except ValidationError as exc:
        assert 'already has active evidence' in str(exc)
        cr.rollback()
    else:
        raise AssertionError('A fresh duplicate package was accepted')
with registry.cursor() as cr:
    model = evidence(cr, reviewer_id)
    row = model.browse(row_id)
    row.action_verify()
    assert row.state == 'verified' and row.request_id.state == 'recorded'
    assert model.search_count([('request_id', '=', request_id)]) == 1
    cr.rollback()
print('FRESH_DUPLICATE_REJECTED_AND_PROPOSAL_REMAINS_UNCLEARED')
