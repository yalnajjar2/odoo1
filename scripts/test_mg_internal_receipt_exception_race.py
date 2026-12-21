"""Run only against a disposable Community database via Odoo shell."""
from odoo import api
from odoo.exceptions import LockError, ValidationError
from odoo.addons.mg_internal_receipt_exception.tests.test_exception import TestInternalReceiptException

assert env.cr.dbname.endswith('_receipt_exception_race')
fixture = TestInternalReceiptException()
fixture.env, fixture.cr = env, env.cr
trip, order, reviewer, _previous = fixture._exception_fixture()
order.mg_internal_receiving_id.backorder_ids.sudo().action_cancel()
match = fixture._record_match(order)
match.with_user(reviewer).action_confirm_match()
values = fixture._observed(match, 'unmatched', 23)
operator, review_uid, order_id = order.env.uid, reviewer.id, order.id
model = 'mg.internal.receipt.exception'
registry = env.registry
env.cr.commit()


def records(cr, uid):
    return api.Environment(cr, uid, {})[model]


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    case = records(left, operator).create(values)
    record_id = case.id
    try:
        records(right, operator).create(values)
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Concurrent exception bypassed the native loading lock')
    left.commit()
print('SOURCE_LOCK_SERIALIZES_EXCEPTION_CREATION')

with registry.cursor() as cr:
    try:
        records(cr, operator).create(values)
    except ValidationError as exc:
        assert 'already covers' in str(exc)
        cr.rollback()
    else:
        raise AssertionError('Duplicate exception escaped after first commit')
with registry.cursor() as cr:
    evidence = records(cr, review_uid).browse(record_id)
    evidence.action_review()
    assert evidence.state == 'reviewed'
    assert records(cr, review_uid).search_count([('order_id', '=', order_id)]) == 1
    assert not evidence.order_id.invoice_id
    assert evidence.match_id.snapshot['totals'][0][2:] == [35, 12, 23]
    cr.rollback()
print('FRESH_DUPLICATE_REFUSED_AND_QUANTITY_STAYS_UNCHANGED')
