from base64 import b64encode
from datetime import timedelta

from odoo import Command, fields
from odoo.exceptions import AccessError, ValidationError
from odoo.tests import TransactionCase, new_test_user, tagged


@tagged('post_install', '-at_install')
class TestPortRelease(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        e = cls.env
        cls.writer = new_test_user(e, login='synthetic_port_release_writer', groups='mg_logistics_core.group_logistics_user')
        cls.manager = new_test_user(e, login='synthetic_port_release_manager', groups='mg_logistics_core.group_logistics_manager')
        cls.vendor = e['res.partner'].create({'name': 'Synthetic release shipper'})
        cls.origin, cls.destination = e['mg.location'].create([
            {'name': code, 'code': code, 'kind': 'port', 'country_id': e.ref('base.ye').id}
            for code in ('RELDOC-LOAD', 'RELDOC-PORT')
        ])
        cls.shipment = e['mg.shipment'].with_user(cls.writer).create({
            'partner_id': cls.vendor.id, 'origin_id': cls.origin.id, 'destination_id': cls.destination.id,
            'leg_ids': [Command.create({'name': 'Synthetic sea leg', 'mode': 'sea',
                                        'origin_id': cls.origin.id, 'destination_id': cls.destination.id})],
        })
        cls.customs, cls.delivery, cls.bill = (cls._doc(code) for code in ('customs', 'delivery', 'bl'))
        cls.now = fields.Datetime.now()
        cls.model = e['mg.port.documentary.release'].with_user(cls.writer)

    @classmethod
    def _doc(cls, kind, attachment=None):
        record = attachment or cls.env['ir.attachment'].create({
            'name': 'Synthetic ' + kind, 'datas': b64encode(('Synthetic bytes ' + kind).encode()),
            'res_model': 'mg.shipment', 'res_id': cls.shipment.id,
        })
        return cls.env['mg.shipment.document'].with_user(cls.writer).create({
            'shipment_id': cls.shipment.id, 'name': 'SYNTHETIC ' + kind + (' reused' if attachment else ''),
            'document_type': kind, 'attachment_id': record.id,
        })

    def _new(self, **vals):
        return self.model.create(dict({
            'leg_id': self.shipment.leg_ids.id, 'authority': 'Synthetic Issuer',
            'external_reference': 'RELEASE-SYNTH', 'issued_at': self.now - timedelta(hours=1),
            'valid_until': self.now + timedelta(hours=1), 'customs_id': self.customs.id,
            'delivery_id': self.delivery.id, 'transport_id': self.bill.id,
        }, **vals))

    def test_verified_withdrawn_and_no_inventory_side_effect(self):
        names = ['stock.move', 'stock.picking', 'mg.port.receipt.evidence', 'mg.transport.trip', 'account.move']
        counts = {name: self.env[name].search_count([]) for name in names if name in self.env}
        release = self._new()
        self.assertFalse(release.effective)
        release.with_user(self.manager).action_verify()
        self.assertTrue(release.effective)
        self.assertEqual(release.review_by_id, self.manager)
        another = self._new(external_reference='REPLACEMENT')
        with self.assertRaises(ValidationError), self.cr.savepoint():
            another.with_user(self.manager).action_verify()
        with self.assertRaises(AccessError):
            release.write({'state': 'draft'})
        wizard = self.env['mg.port.release.withdraw'].with_user(self.manager).create({
            'release_id': release.id, 'reason': 'Synthetic revoked notice',
        })
        wizard.action_withdraw()
        self.assertFalse(release.effective)
        self.assertEqual(release.withdrawal_reason, 'Synthetic revoked notice')
        another.with_user(self.manager).action_verify()
        self.assertEqual(self.shipment.state, 'draft')
        self.assertEqual({name: self.env[name].search_count([]) for name in counts}, counts)

    def test_document_checks_independent_review_and_expiry(self):
        incomplete = self._new(customs_id=False)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            incomplete.with_user(self.manager).action_verify()
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._new(customs_id=self.bill.id)
        reuse = self._doc('customs', self.bill.attachment_id)
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self._new(customs_id=reuse.id)
        expired = self._new(valid_until=self.now - timedelta(seconds=1))
        with self.assertRaises(ValidationError), self.cr.savepoint():
            expired.with_user(self.manager).action_verify()
        draft = self._new()
        draft.with_user(self.manager).write({'authority': 'Edited by reviewer'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            draft.with_user(self.manager).action_verify()
