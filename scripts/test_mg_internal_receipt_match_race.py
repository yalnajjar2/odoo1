"""Run via Odoo shell on a disposable Community database only."""
from odoo import api
from odoo.exceptions import LockError
from odoo.addons.mg_internal_receipt_match.tests.test_receipt import TestInternalReceiptMatch

assert env.cr.dbname.endswith('_receipt_match_race')
fixture = TestInternalReceiptMatch()
fixture.env, fixture.cr = env, env.cr
trip, order, reviewer = fixture._match_fixture()
fixture._accept_stock(order.mg_internal_receiving_id, 12)
order_id, operator_id, reviewer_id = order.id, order.env.uid, reviewer.id
registry = env.registry
env.cr.commit()


def actor_order(cr, uid):
    return api.Environment(cr, uid, {})['mg.transport.order'].browse(order_id)


with registry.cursor() as left, registry.cursor() as right:
    left.execute('select pg_backend_pid()')
    right.execute('select pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    action = actor_order(left, operator_id).action_mg_capture_internal_receipt()
    try:
        actor_order(right, operator_id).action_mg_capture_internal_receipt()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Parallel capture bypassed original picking lock')
    left.commit()
print('ORIGINAL_PICKING_SERIALIZES_RECEIPT_MATCH')

with registry.cursor() as cr:
    order = actor_order(cr, operator_id)
    retry = order.action_mg_capture_internal_receipt()
    assert retry['res_id'] == action['res_id']
    model = order.env[action['res_model']]
    assert model.search_count([('order_id', '=', order.id)]) == 1
    match = model.browse(action['res_id']).with_user(reviewer_id)
    match.action_confirm_match()
    assert match.receipt_state == 'partial' and match.snapshot['totals'][0][2:] == [35, 12, 23]
    assert order.mg_internal_receiving_id.backorder_ids.state != 'done' and not order.invoice_id
    cr.rollback()
print('RETRY_RETURNS_ONE_PARTIAL_MATCH_WITHOUT_STOCK_ACTION')

from odoo.exceptions import ValidationError

with registry.cursor() as cr:
    order = actor_order(cr, operator_id)
    backorder = order.mg_internal_receiving_id.backorder_ids.sudo()
    backorder.action_assign()
    backorder.move_ids.quantity = 23
    package = backorder.env['stock.package'].create({'name': 'SYN-UNMATCHED-RECEIPT-PACKAGE'})
    backorder.move_line_ids.result_package_id = package
    backorder.move_ids.picked = True
    backorder.with_context(skip_backorder=True).button_validate()
    assert backorder.state == 'done'
    try:
        order.action_mg_capture_internal_receipt()
    except ValidationError as exc:
        assert 'matching original loading' in str(exc)
    else:
        raise AssertionError('Unexpected new packaging was incorrectly accepted as original cargo')
    cr.rollback()
print('UNSUPPORTED_REPACKAGING_REJECTED_WITHOUT_FABRICATED_MATCH')
