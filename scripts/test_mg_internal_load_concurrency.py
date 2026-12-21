"""Odoo 19 shell probe; run only on a disposable synthetic database clone."""
from odoo import api
from odoo.exceptions import LockError, ValidationError
from odoo.addons.mg_internal_dispatch_plan.tests.test_plan import TestInternalDispatchPlan

assert env.cr.dbname.endswith('_load_race'), 'Run only in a disposable probe database'
fixture = TestInternalDispatchPlan()
fixture.env = env
fixture.cr = env.cr
trip, _destination = fixture._make_internal_draft(packaged=True)
trip_id, actor_id = trip.id, trip.env.uid
registry, root = env.registry, env.uid
env.cr.commit()

with registry.cursor() as left, registry.cursor() as right:
    left.execute('SELECT pg_backend_pid()')
    right.execute('SELECT pg_backend_pid()')
    assert left.fetchone() != right.fetchone()
    a, b = api.Environment(left, actor_id, {}), api.Environment(right, actor_id, {})
    trip_a, trip_b = a['mg.transport.trip'].browse(trip_id), b['mg.transport.trip'].browse(trip_id)
    assert not trip_b.load_ids
    trip_a.action_mg_import_internal_loads()
    allocation_id = trip_a.load_ids.id
    try:
        trip_b.action_mg_import_internal_loads()
    except LockError:
        right.rollback()
    else:
        raise AssertionError('Second session acquired the locked loading plan')
    left.commit()

with registry.cursor() as cr:
    actor = api.Environment(cr, actor_id, {})
    trip = actor['mg.transport.trip'].browse(trip_id)
    assert trip.action_mg_import_internal_loads()['res_id'] == trip_id
    load = trip.load_ids
    assert load.id == allocation_id and load.quantity == 35
    assert actor['mg.transport.load'].search_count([('mg_loading_move_line_id', '=', load.mg_loading_move_line_id.id)]) == 1
    assert trip.state == 'draft' and not trip.actual_start
    cr.commit()
print('TWO_POSTGRES_SESSIONS_ONE_LOAD_ALLOCATION')

with registry.cursor() as cr:
    admin = api.Environment(cr, root, {})
    trip = admin['mg.transport.trip'].browse(trip_id)
    order = trip.mg_internal_trip_order_id
    source, destination = order.mg_internal_loading_id, order.mg_internal_receiving_id
    line = trip.load_ids
    product = line.mg_loading_product_id
    destination.action_assign()
    destination.move_ids.quantity = 35
    destination.move_ids.picked = True
    destination.with_context(skip_backorder=True).button_validate()
    assert destination.state == 'done'
    locations = [source.location_id, source.location_dest_id, destination.location_dest_id]
    assert [sum(admin['stock.quant'].search([('product_id', '=', product.id),
        ('location_id', '=', loc.id)]).mapped('quantity')) for loc in locations] == [63, 0, 35]
    try:
        trip.with_user(actor_id).action_mg_import_internal_loads()
    except ValidationError:
        pass
    else:
        raise AssertionError('The closed destination must stop re-import')
    assert trip.load_ids.id == allocation_id and trip.state == 'draft'
    cr.rollback()
print('NATIVE_RECEIPT_BALANCES_63_0_35_WITHOUT_TRIP_DISPATCH')
