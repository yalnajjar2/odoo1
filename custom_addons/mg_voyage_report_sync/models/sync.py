import json

from odoo import _, api, models
from odoo.exceptions import ValidationError

MAX_REPORTS = 20
MAX_BYTES = 65536


class VoyageReport(models.Model):
    _inherit = 'mg.voyage.noon.report'

    @api.model
    def sync_offline_batch(self, voyage_id, envelope):
        """One authenticated voyage, one atomic transaction, native reports only."""
        voyage = self._report_parent(voyage_id)
        self.check_access('read')
        if (type(envelope) is not dict or set(envelope) != {'version', 'reports'}
                or type(envelope['version']) is not int or envelope['version'] != 1
                or type(envelope['reports']) is not list
                or not 1 <= len(envelope['reports']) <= MAX_REPORTS):
            raise ValidationError(_('Send a version 1 envelope with 1 to 20 voyage reports.'))
        try:
            size = len(json.dumps(envelope, ensure_ascii=False, allow_nan=False).encode('utf-8'))
        except (TypeError, ValueError, RecursionError):
            raise ValidationError(_('Send a valid JSON batch.')) from None
        if size > MAX_BYTES:
            raise ValidationError(_('The voyage report batch exceeds 64 KiB.'))
        prepared = []
        for entry in envelope['reports']:
            if type(entry) is not dict or set(entry) != {'message_uuid', 'payload'}:
                raise ValidationError(_('Each report must contain its UUID and report payload only.'))
            key = self._canonical_uuid(entry['message_uuid'])
            # Validate before writing, but preserve the original payload for the
            # native ingestion API and its own normalization and access checks.
            self._normalise_report_payload(voyage, entry['payload'])
            prepared.append((key, entry['payload']))
        acknowledgements = []
        with self.env.cr.savepoint():
            for key, payload in prepared:
                report_id = self.ingest(voyage.id, key, payload)
                acknowledgements.append({'message_uuid': key, 'report_id': report_id})
        return {'version': 1, 'voyage_id': voyage.id, 'acknowledgements': acknowledgements}
