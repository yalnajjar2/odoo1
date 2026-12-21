from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Match(models.Model):
    _inherit = 'mg.internal.receipt.match'

    def action_mg_receipt_exceptions(self):
        self.ensure_one()
        self.check_access('read')
        self.order_id._mg_receipt_scope()
        return {'type': 'ir.actions.act_window', 'name': _('Internal receipt exceptions'),
                'res_model': 'mg.internal.receipt.exception', 'view_mode': 'list,form',
                'domain': [('match_id', '=', self.id)], 'context': {'default_match_id': self.id}}


class ReceiptException(models.Model):
    _name = 'mg.internal.receipt.exception'
    _description = 'Internal Receipt Exception Evidence'
    _rec_name = 'reference'
    _check_company_auto = True
    _order = 'id desc'

    match_id = fields.Many2one('mg.internal.receipt.match', required=True, readonly=True,
                               check_company=True, ondelete='restrict')
    order_id = fields.Many2one(related='match_id.order_id', store=True, index=True)
    company_id = fields.Many2one(related='match_id.company_id', store=True, index=True)
    kind = fields.Selection([('unmatched', 'Unmatched balance, loss not established'),
                             ('damage', 'Observed damage on received goods')], required=True)
    native_line_id = fields.Many2one('stock.move.line', required=True, ondelete='restrict', check_company=True,
                                    string='Original stock line')
    eligible_line_ids = fields.Many2many('stock.move.line', compute='_compute_eligible_lines')
    quantity = fields.Float(required=True, digits='Product Unit')
    uom_id = fields.Many2one('uom.uom', readonly=True, ondelete='restrict', string='Stock unit')
    product_id = fields.Many2one('product.product', readonly=True, ondelete='restrict')
    reference = fields.Char(required=True, string='Observation or incident reference')
    reason = fields.Text(required=True, string='Observation and reason')
    observed_at = fields.Datetime(required=True)
    snapshot_key = fields.Char(required=True, readonly=True)
    slot = fields.Integer(required=True, readonly=True)
    state = fields.Selection([('recorded', 'Recorded'), ('reviewed', 'Reviewed evidence'),
                              ('superseded', 'Superseded')], required=True, readonly=True)
    reviewed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    reviewed_at = fields.Datetime(readonly=True)
    superseded_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    superseded_at = fields.Datetime(readonly=True)
    _active_case = models.Constraint('UNIQUE(order_id, kind, snapshot_key, slot)',
                                    'Only one current exception for each original stock group or receipt line.')

    @api.depends('match_id.snapshot', 'kind')
    def _compute_eligible_lines(self):
        for case in self:
            snap = case.match_id.snapshot or {}
            if case.kind == 'unmatched':
                pending = {tuple(row[0]) for row in snap.get('totals', []) if row[4] > 0}
                ids = [row[0] for row in snap.get('cargo', []) if tuple(row[1]) in pending]
            elif case.kind == 'damage':
                ids = [row[1] for row in snap.get('receipts', [])]
            else:
                ids = []
            case.eligible_line_ids = self.env['stock.move.line'].search([('id', 'in', ids)])

    @api.model
    @api.private
    def _mg_current_match(self, match):
        match.ensure_one()
        match.check_access('read')
        snapshot = match.order_id._mg_internal_receipt_snapshot()
        match.lock_for_update(allow_referencing=True)
        match.invalidate_recordset()
        last = self.env[match._name].search([('order_id', '=', match.order_id.id)], limit=1)
        if last != match or not match.confirmed_by or match.snapshot != snapshot:
            raise ValidationError(_('Use the latest independently confirmed receipt match.'))
        return snapshot

    @api.model
    def _mg_exception_limit(self, snap, kind, line):
        line.ensure_one()
        line.check_access('read')
        if kind == 'unmatched':
            # A native open backorder is work still expected, not loss or a shortage.
            if (snap['status'] != 'partial' or not any(row[2] == 'cancel' for row in snap['chain'])
                    or any(row[2] not in ('done', 'cancel') for row in snap['chain'])):
                raise ValidationError(_('Record an unmatched exception only after the native receipt chain closes with a cancelled backorder.'))
            cargo = next((row for row in snap['cargo'] if row[0] == line.id), None)
            total = next((row for row in snap['totals'] if cargo and row[0] == cargo[1]), None)
            if total:
                key, uom, _loaded, _received, limit = total
                return ':'.join(map(str, key)), uom, key[1], limit, line.picking_id.date_done
        if kind == 'damage':
            received = next((row for row in snap['receipts'] if row[1] == line.id), None)
            if received:
                _picking, native_id, key, uom, limit = received
                return str(native_id), uom, key[1], limit, line.picking_id.date_done
        raise ValidationError(_('Select an original stock line that matches this type of exception.'))

    @api.model
    def _mg_check_observation(self, values, limit, unit, earliest):
        quantity = values.get('quantity')
        observed = fields.Datetime.to_datetime(values.get('observed_at'))
        if (type(quantity) not in (int, float) or not isfinite(quantity) or unit.compare(quantity, 0) <= 0
                or quantity > limit + 1e-9 or unit.compare(quantity, limit) > 0):
            raise ValidationError(_('The reported quantity must be positive and cannot exceed the affected original quantity.'))
        if (not (values.get('reference') or '').strip() or not (values.get('reason') or '').strip()
                or not observed or not earliest or observed < earliest or observed > fields.Datetime.now()):
            raise ValidationError(_('Record the actual observation time, reference and reason.'))

    @api.model_create_multi
    def create(self, values_list):
        keys = {'match_id', 'kind', 'native_line_id', 'quantity', 'reference', 'reason', 'observed_at'}
        if len(values_list) != 1 or values_list[0].keys() - keys:
            raise AccessError(_('Record one exception without supplying review or settlement fields.'))
        values = dict(values_list[0])
        match = self.env['mg.internal.receipt.match'].browse(values.get('match_id') or self.env.context.get('default_match_id'))
        line = self.env['stock.move.line'].browse(values.get('native_line_id'))
        if not match or not line:
            raise ValidationError(_('Select the receipt match and an original stock line.'))
        snap = self._mg_current_match(match)
        key, uom, product, limit, earliest = self._mg_exception_limit(snap, values.get('kind'), line)
        self._mg_check_observation(values, limit, self.env['uom.uom'].browse(uom), earliest)
        existing = self.search([('order_id', '=', match.order_id.id), ('kind', '=', values['kind']),
                                ('snapshot_key', '=', key), ('slot', '=', 1)], limit=1)
        if existing:
            raise ValidationError(_('A current exception already covers this stock group or receipt line.'))
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(ReceiptException, self.with_context(clean)).create(dict(
            values, match_id=match.id, uom_id=uom, product_id=product, snapshot_key=key, slot=1, state='recorded'))

    def write(self, vals):
        raise AccessError(_('Recorded receipt exceptions are read-only.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_exception_history(self):
        raise AccessError(_('Keep the original exception evidence.'))

    def _mg_authorize_review(self):
        self.ensure_one()
        self.check_access('write')
        if (not self.env.user.has_group('mg_internal_receipt_exception.group_receipt_exception_reviewer')
                or self.create_uid == self.env.user):
            raise AccessError(_('A different authorized exception reviewer is required.'))

    def action_review(self):
        self._mg_authorize_review()
        snap = self._mg_current_match(self.match_id)
        self.lock_for_update()
        self.invalidate_recordset()
        if self.slot != 1:
            raise ValidationError(_('A superseded exception cannot be reviewed.'))
        key, uom, product, limit, earliest = self._mg_exception_limit(snap, self.kind, self.native_line_id)
        if (key, uom, product) != (self.snapshot_key, self.uom_id.id, self.product_id.id):
            raise ValidationError(_('The source stock evidence changed.'))
        self._mg_check_observation({
            'quantity': self.quantity, 'observed_at': self.observed_at,
            'reference': self.reference, 'reason': self.reason,
        }, limit, self.uom_id, earliest)
        if self.state == 'reviewed':
            return True
        return super().write({'state': 'reviewed', 'reviewed_by': self.env.uid, 'reviewed_at': fields.Datetime.now()})

    def action_supersede(self):
        self._mg_authorize_review()
        self.order_id._mg_receipt_scope()
        self.order_id.mg_internal_loading_id.lock_for_update(allow_referencing=True)
        self.lock_for_update()
        self.invalidate_recordset()
        if self.state == 'superseded':
            return True
        return super().write({'state': 'superseded', 'slot': -self.id,
                              'superseded_by': self.env.uid, 'superseded_at': fields.Datetime.now()})
