from odoo.tests.common import TransactionCase, tagged
from odoo.exceptions import AccessError, ValidationError


@tagged('post_install', '-at_install')
class TestVessel(TransactionCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.company = cls.env.company
        cls.vessel_type = cls.env['mg.vessel.type'].create({'name': 'Test bulk carrier'})
        cls.vessel = cls.env['mg.vessel'].create({
            'name': 'Test Vessel', 'code': 'TEST-VSL', 'vessel_type_id': cls.vessel_type.id,
            'imo_number': '9074729', 'operational_state': 'available',
        })

    def test_reservation_revision_is_private(self):
        with self.assertRaises(AccessError):
            self.vessel.write({'reservation_revision': 25})
        vessel = self.env['mg.vessel'].with_context(default_reservation_revision=25).create({
            'name': 'Context protected', 'code': 'CTX-VSL', 'vessel_type_id': self.vessel_type.id})
        self.assertEqual(vessel.reservation_revision, 0)
        vessel._lock_reservations()
        self.assertEqual(vessel.reservation_revision, 1)

    def test_imo_checksum(self):
        with self.assertRaises(ValidationError), self.cr.savepoint():
            self.vessel.write({'imo_number': '9074728'})

    def test_history_is_immutable(self):
        self.vessel.write({'operational_state': 'maintenance'})
        history = self.vessel.history_ids
        self.assertEqual(len(history), 1)
        self.assertEqual(history.operational_state, 'available')
        with self.assertRaises(AccessError):
            history.write({'operational_state': 'available'})
        with self.assertRaises(AccessError):
            self.env['mg.vessel.history'].create({'vessel_id': self.vessel.id})
        with self.assertRaises(AccessError):
            history.unlink()

    def test_certificate_full_voyage_validity(self):
        certificate_type = self.env['mg.marine.certificate.type'].create({'name': 'Safety certificate', 'code': 'SAFETY'})
        self.vessel_type.write({'certificate_type_ids': [(4, certificate_type.id)], 'block_critical_maintenance': False})
        self.assertTrue(self.vessel._readiness_errors('2026-01-01 00:00:00', '2026-01-10 00:00:00'))
        self.env['mg.vessel.certificate'].create({
            'vessel_id': self.vessel.id, 'certificate_type_id': certificate_type.id,
            'reference': 'TEST-CERT', 'valid_from': '2025-01-01', 'valid_until': '2026-01-09',
        })
        self.assertTrue(self.vessel._readiness_errors('2026-01-01 00:00:00', '2026-01-10 00:00:00'))
        self.vessel.certificate_ids.write({'valid_until': '2026-01-10'})
        self.assertFalse(self.vessel._readiness_errors('2026-01-01 00:00:00', '2026-01-10 00:00:00'))

    def test_view_distinguishes_operational_status_and_voyage_readiness(self):
        self.env['res.lang']._activate_lang('ar_001')
        self.env['ir.module.module'].search([('name', '=', 'mg_vessel')])._update_translations(
            filter_lang='ar_001',
        )
        views = (
            ('mg.vessel', 'vessel_form',
             ('Vessel identity and status', 'Gross tonnage (GT)', 'of tracked fields', 'full voyage period'),
             ('هوية السفينة وحالتها التشغيلية', 'الحمولة الإجمالية (GT)', 'للحقول الخاضعة للتتبّع', 'طوال مدة الرحلة')),
            ('mg.vessel.certificate', 'certificate_form',
             ('Certificate identity', 'Validity and supporting evidence'), ('بيانات تعريف الشهادة', 'مدة السريان')),
            ('mg.vessel.type', 'vessel_type_form',
             ('Configured readiness checks', 'not a safe manning certificate'), ('ضوابط الجاهزية المهيّأة', 'إذن الإبحار')),
        )
        for model, xmlid, en, ar in views:
            for lang, terms in (('en_US', en), ('ar_001', ar)):
                arch = self.env[model].with_context(lang=lang).get_view(
                    self.env.ref('mg_vessel.' + xmlid).id, 'form',
                )['arch']
                for term in terms:
                    self.assertIn(term, arch)
        if self.env.ref('mg_maritime_core.vessel_maritime_form', raise_if_not_found=False):
            arch = self.vessel.get_view(self.env.ref('mg_vessel.vessel_form').id, 'form')['arch']
            self.assertIn('name="beneficial_owner_id"', arch)
            self.assertIn('name="action_holds"', arch)
