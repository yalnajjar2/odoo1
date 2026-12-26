from uuid import uuid4

from odoo.exceptions import AccessError, ValidationError
from odoo.tests import tagged
from odoo.addons.mg_voyage_control.tests.test_reports import TestVoyageDailyReports


@tagged('post_install', '-at_install')
class TestOfflineReports(TestVoyageDailyReports):
    def _batch(self, voyage, entries, actor=None):
        return self._as(self.env['mg.voyage.noon.report'], actor).sync_offline_batch(
            voyage.id, {'version': 1, 'reports': entries})

    def _entry(self, voyage, **vals):
        return {'message_uuid': str(uuid4()), 'payload': self._report_payload(voyage, **vals)}

    def test_batch_exact_retry_and_unique_native_reports(self):
        voyage = self._start(self._voyage())
        noon = self._entry(voyage)
        fuel = self._entry(voyage, report_type='bunker')
        original = self._batch(voyage, [noon, fuel])
        self.assertEqual(self._batch(voyage, [noon, fuel]), original)
        self.assertEqual(len({x['report_id'] for x in original['acknowledgements']}), 2)
        self.assertEqual(self._batch(voyage, [dict(noon, message_uuid=noon['message_uuid'].upper())])[
            'acknowledgements'][0], original['acknowledgements'][0])

    def test_batch_conflict_rolls_back_prior_element(self):
        voyage = self._start(self._voyage())
        noon = self._entry(voyage)
        original = self._batch(voyage, [noon])
        fuel = self._entry(voyage, report_type='bunker')
        conflict = dict(noon, payload=dict(noon['payload'], remarks='Synthetic conflict'))
        with self.assertRaises(ValidationError):
            self._batch(voyage, [fuel, conflict])
        model = self._as(self.env['mg.voyage.noon.report'])
        self.assertFalse(model.search([('source_uuid', '=', fuel['message_uuid'])]))
        self.assertEqual(self._batch(voyage, [noon]), original)

    def test_batch_access_and_envelope_guards(self):
        voyage = self._start(self._voyage())
        entry = self._entry(voyage)
        with self.assertRaises(AccessError):
            self._batch(voyage, [entry], self.env.ref('base.public_user'))
        with self.assertRaises(ValidationError):
            self._batch(voyage, [entry] * 21)
        with self.assertRaises(ValidationError):
            self._batch(voyage, [dict(entry, company_id=self.foreign_company.id)])
        with self.assertRaises(ValidationError):
            self._batch(voyage, [dict(entry, payload=dict(entry['payload'], remarks='x' * 66000))])
        self.maker.company_ids += self.foreign_company
        foreign_context = self.env['mg.voyage.noon.report'].with_user(self.maker).with_context(
            allowed_company_ids=self.foreign_company.ids)
        with self.assertRaises(AccessError):
            foreign_context.sync_offline_batch(voyage.id, {'version': 1, 'reports': [entry]})

    def test_lost_receipt_mixed_retry_keeps_original_after_filed_correction(self):
        voyage = self._start(self._voyage())
        noon = self._entry(voyage)
        original = self._batch(voyage, [noon])['acknowledgements'][0]
        reports = self._as(self.env['mg.voyage.noon.report'])
        first = reports.browse(original['report_id'])
        receipt = first.read(['received_at', 'source_uuid', 'remarks', 'state'])[0]

        correction = reports.browse(first.action_create_correction(
            'Correct the bridge log distance')['res_id'])
        correction.write({'distance_nm': 11})
        correction.action_file()

        fuel = self._entry(voyage, report_type='bunker')
        mixed = self._batch(voyage, [fuel, noon])
        self.assertEqual(mixed['voyage_id'], voyage.id)
        self.assertEqual(mixed['version'], 1)
        new_ack, replay_ack = mixed['acknowledgements']
        self.assertEqual(new_ack['message_uuid'], fuel['message_uuid'])
        self.assertEqual(replay_ack, original)
        self.assertNotEqual(replay_ack['report_id'], correction.id)
        self.assertEqual(self._batch(voyage, [noon, fuel])['acknowledgements'], [replay_ack, new_ack])
        self.assertEqual(first.read(['received_at', 'source_uuid', 'remarks', 'state'])[0], receipt)
        self.assertEqual(correction.previous_report_id, first)
        self.assertEqual(correction.state, 'filed')
        self.assertEqual(set(reports.search([('voyage_id', '=', voyage.id)]).ids),
                         {first.id, correction.id, new_ack['report_id']})
