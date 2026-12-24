"""Odoo shell data-retention check; synthetic SP14 plan CI database only."""
import json
import os
from pathlib import Path
from uuid import uuid4

from odoo import Command, fields
from odoo.tests import new_test_user


assert env.cr.dbname == 'mg_mms_sp14_plan_ci'
mode = os.environ['MG_PLAN_MODE']
assert mode in {'seed', 'check'}
out = Path('.runtime/sp14-plan-fixture.json')
Plan = env['mg.marine.environment.plan']


def snapshot(plan):
    return {'id': plan.id, 'company': plan.company_id.id, 'vessel': plan.vessel_id.id,
            'code': plan.code, 'planned_on': str(plan.planned_on), 'purpose': plan.purpose,
            'sources': [{
                'id': link.id, 'reading': link.reading_id.id,
                'quantity_at_source': link.reading_id.quantity, 'uom_at_source': link.reading_id.uom_id.id,
                'revision_of': link.reading_id.correction_of_id.id,
            } for link in plan.observation_ids.sorted('id')]}


if mode == 'seed':
    company = env.company
    actor = new_test_user(
        env(context=dict(env.context, no_reset_password=True)), login='synthetic_plan_filer',
        company_id=company.id, company_ids=[Command.set(company.ids)],
        groups='mg_logistics_core.group_logistics_user,mg_marine_environment_factor.group_filer',
    )
    kg = env.ref('uom.product_uom_kgm')
    product = env['product.product'].create({'name': 'Synthetic preservation fuel', 'uom_id': kg.id})
    kind = env['mg.vessel.type'].create({'name': 'Synthetic observation vessel class'})
    ship = env['mg.vessel'].create({'name': 'Synthetic plan ship', 'code': 'SYN-OBS-KEEP', 'vessel_type_id': kind.id})
    tank = env['mg.bunker.tank'].create({
        'name': 'Synthetic tank', 'code': 'SYN-TANK', 'capacity': 100, 'vessel_id': ship.id,
        'product_id': product.id, 'uom_id': kg.id, 'specification_reference': 'Synthetic tank specification',
    })
    plan = Plan.with_user(actor).create({
        'code': 'SYN-OBS-KEEP', 'vessel_id': ship.id, 'planned_on': '2026-12-24', 'purpose': 'Synthetic observation only',
    })
    assert not plan.observation_ids
    readings = env['mg.bunker.reading'].with_user(actor)
    source = {'tank_id': tank.id, 'observed_at': fields.Datetime.now()}
    original = readings.create({**source, 'quantity': 20, 'client_reference': str(uuid4())})
    corrected = readings.create({**source, 'quantity': 19, 'client_reference': str(uuid4()),
                                 'correction_of_id': original.id, 'correction_reason': 'Synthetic correction'})
    env['mg.marine.environment.observation.link'].with_user(actor).create([
        {'plan_id': plan.id, 'reading_id': identity} for identity in (original.id, corrected.id)
    ])
    env.cr.commit()
    out.write_text(json.dumps(snapshot(plan), sort_keys=True))
    print('ENVIRONMENTAL_PLAN_SYNTHETIC_REFERENCES_SEEDED')
else:
    expected = json.loads(out.read_text())
    plan = Plan.browse(expected['id']).exists()
    assert plan and len(expected['sources']) == 2 and snapshot(plan) == expected
    assert expected['sources'][1]['revision_of'] == expected['sources'][0]['reading']
    print('ENVIRONMENTAL_PLAN_RETENTION_OK')
