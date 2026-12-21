from base64 import b64encode
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, UserError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPortDischarge(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.actor = new_test_user(e, login='port_tally_manager', groups='mg_logistics_core.group_logistics_manager')
        cls.viewer = new_test_user(e, login='port_tally_viewer', groups='mg_logistics_core.group_logistics_user')
        cls.unit = e.ref('uom.product_uom_ton')
        cls.vendor = e['res.partner'].create({'name': 'Synthetic ocean shipper'})
        cls.start, cls.end = e['mg.location'].create([
            {'name': key, 'code': key, 'kind': 'port', 'country_id': e.ref('base.ye').id}
            for key in ('OBS-LOAD', 'OBS-DISCHARGE')])
        cls.shipment = e['mg.shipment'].with_user(cls.actor).create({
            'partner_id': cls.vendor.id, 'origin_id': cls.start.id, 'destination_id': cls.end.id,
            'line_ids': [Command.create({'name': 'Synthetic goods', 'uom_id': cls.unit.id, 'quantity': 100})],
            'leg_ids': [Command.create({'name': 'Synthetic sea leg', 'mode': 'sea',
                                         'origin_id': cls.start.id, 'destination_id': cls.end.id})],
        })
        cls.now = fields.Datetime.now()
        cls.arrival_model = e['mg.port.arrival'].with_user(cls.actor)
        cls.tally_model = e['mg.port.discharge.tally'].with_user(cls.actor)
        file = e['ir.attachment'].create({
            'name': 'Synthetic bill.txt', 'datas': b64encode(b'Synthetic declaration, 100 tonnes'),
            'res_model': 'mg.shipment', 'res_id': cls.shipment.id,
        })
        cls.bill = e['mg.shipment.document'].with_user(cls.actor).create({
            'shipment_id': cls.shipment.id, 'document_type': 'bl', 'name': 'SYNTH-100', 'attachment_id': file.id,
        })

    def _arrival(self, **vals):
        return self.arrival_model.create(dict({
            'leg_id': self.shipment.leg_ids.id, 'arrived_at': self.now - timedelta(hours=1), 'reference': 'SYNTH-ATA',
        }, **vals))

    def _tally(self, event, **vals):
        return self.tally_model.create(dict({
            'arrival_id': event.id, 'cargo_id': self.shipment.line_ids.id, 'bill_id': self.bill.id,
            'declared_qty': 100, 'discharged_qty': 98, 'stage': 'final', 'observed_at': self.now,
            'evidence_ref': 'SYNTH-TALLY',
        }, **vals))

    def test_actual_arrival_and_final_shortage_do_not_change_inventory(self):
        models = ['stock.move', 'stock.picking', 'mg.port.receipt.evidence', 'mg.transport.trip', 'account.move']
        before = {name: self.env[name].search_count([]) for name in models if name in self.env}
        ev = self._arrival()
        partial = self._tally(ev, stage='partial', discharged_qty=60)
        self.assertEqual(partial.shortage, 0)
        final = self._tally(ev, reason='Completed discharge')
        self.assertEqual(final.revision, 2)
        self.assertEqual(final.previous_id, partial)
        self.assertEqual((final.declared_qty, final.discharged_qty, final.shortage, final.excess), (100, 98, 2, 0))
        self.assertEqual(final.unit_id, self.unit)
        self.assertEqual(self.shipment.state, 'draft')
        self.assertEqual({name: self.env[name].search_count([]) for name in before}, before)
        with self.assertRaises(AccessError):
            final.write({'shortage': 0})

    def test_new_evidence_respects_scope_time_and_history(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._arrival(arrived_at=self.now + timedelta(days=1))
        ev = self._arrival()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._arrival()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._tally(ev, observed_at=ev.arrived_at - timedelta(seconds=1))
        self._tally(ev)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._tally(ev)
        revised = self._tally(ev, discharged_qty=101, reason='Corrected tally')
        self.assertEqual((revised.shortage, revised.excess), (0, 1))
        with self.assertRaises(UserError), self.cr.savepoint():
            self.shipment.leg_ids.write({'destination_id': self.start.id})
        with self.assertRaises(AccessError):
            self.arrival_model.with_user(self.viewer).create({'leg_id': self.shipment.leg_ids.id})
