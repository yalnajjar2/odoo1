"""Seed and verify synthetic reference rows in the isolated SP14 CI database only."""
import json
import os
from pathlib import Path

from odoo import Command
from odoo.tests import new_test_user


assert env.cr.dbname == 'mg_mms_sp14_factors_ci'
mode = os.environ['MG_FACTOR_MODE']
assert mode in {'seed', 'check'}
out = Path('.runtime/sp14-factor-fixture.json')
Factor = env['mg.marine.environment.factor']


def snapshot(ids):
    rows = Factor.browse(ids).exists()
    assert rows.ids == ids
    return [{
        'id': p.id, 'company': p.company_id.id, 'code': p.code, 'edition': p.edition,
        'value': p.coefficient, 'numerator': p.result_uom_id.id, 'denominator': p.basis_uom_id.id,
        'state': p.state, 'reviewer': p.reviewed_by_id.id, 'reviewed_at': str(p.reviewed_at),
        'citation': p.source_reference,
    } for p in rows]


if mode == 'seed':
    actor_env = env(context=dict(env.context, no_reset_password=True))

    def actor(name, role):
        return new_test_user(
            actor_env, login='synthetic_environment_' + name, company_id=env.company.id,
            company_ids=[Command.set(env.company.ids)], groups='mg_logistics_core.group_logistics_user,' + role,
        )

    filer = actor('filer', 'mg_marine_environment_factor.group_filer')
    reviewer = actor('reviewer', 'mg_marine_environment_factor.group_reviewer')
    rows = Factor.with_user(filer).create([
        {'code': 'SYN-FACTOR-KEEP', 'edition': edition, 'indicator': 'Synthetic indicator',
         'coefficient': value, 'source_reference': 'Synthetic reference ' + edition,
         'scope_notes': 'Synthetic scope only', 'result_uom_id': env.ref('uom.product_uom_kgm').id,
         'basis_uom_id': env.ref('uom.product_uom_unit').id}
        for edition, value in (('E1', '123456789012.123456789012'), ('E2', '2'))
    ])
    rows[0].with_user(reviewer).action_record_source_review()
    env.cr.commit()
    out.write_text(json.dumps(snapshot(rows.ids), sort_keys=True))
    print('ENVIRONMENTAL_FACTORS_SYNTHETIC_EDITIONS_SEEDED')
else:
    saved = json.loads(out.read_text())
    assert len(saved) == 2 and [row['state'] for row in saved] == ['reviewed', 'filed']
    assert snapshot([row['id'] for row in saved]) == saved
    print('ENVIRONMENTAL_FACTORS_RETENTION_OK')
