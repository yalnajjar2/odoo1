from collections import defaultdict
from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class TransportOrder(models.Model):
    _inherit = 'mg.transport.order'

    def _mg_receipt_scope(self):
        self.ensure_one()
        self.check_access('read')
        if not self.mg_internal_loading_id or not self.mg_internal_receiving_id:
            raise ValidationError(_('Destination matching is restricted to original internal transfers.'))
        self.mg_internal_loading_id._mg_internal_scope()
        self.mg_internal_receiving_id.check_access('read')

    @api.private
    def _mg_internal_receipt_snapshot(self):
        self._mg_receipt_scope()
        load, root = self.mg_internal_loading_id, self.mg_internal_receiving_id
        load.lock_for_update(allow_referencing=True)
        load.invalidate_recordset()
        company, transit, destination = self.company_id, load.location_dest_id, root.location_dest_id
        if (load.state != 'done' or load.company_id != company or load.sale_id
                or load.picking_type_code != 'internal' or load.location_id.usage != 'internal'
                or load.location_id.company_id != company
                or not load.location_id.parent_path.startswith(self.mg_internal_origin_id.lot_stock_id.parent_path)
                or transit.usage != 'transit' or transit.company_id != company
                or self.mg_internal_origin_id == self.mg_internal_destination_id
                or destination.usage != 'internal' or destination.company_id != company
                or not destination.parent_path.startswith(self.mg_internal_destination_id.lot_stock_id.parent_path)):
            raise ValidationError(_('Loading and receipt must use the original company transit and warehouse locations.'))

        # Discover only native backorders, locking each parent before enumerating children.
        Pick = self.env['stock.picking']
        seen, frontier = Pick, root
        while frontier:
            if (frontier & seen) or len(seen) + len(frontier) > 200:
                raise ValidationError(_('The destination backorder chain needs separate review.'))
            frontier.check_access('read')
            frontier.sorted('id').lock_for_update(allow_referencing=True)
            frontier.invalidate_recordset()
            seen |= frontier
            # Count only within the established company. Discover hidden children to
            # fail closed at check_access, never omit them from the matched quantity.
            frontier = Pick.browse(Pick.sudo().search([
                ('backorder_id', 'in', frontier.ids), ('company_id', '=', company.id),
            ], order='id').ids)
        done = seen.filtered(lambda p: p.state == 'done')
        if any(p.company_id != company or p.picking_type_code != 'internal' or p.sale_id or p.return_id
               or p.location_id != transit or p.location_dest_id != destination for p in seen):
            raise ValidationError(_('The destination chain contains an unrelated transfer.'))

        loading_lines = load.move_line_ids.filtered(lambda line: line.quantity > 0)
        if not loading_lines or loading_lines != self.line_ids.mg_internal_move_line_id:
            raise ValidationError(_('The original loading lines no longer match the order.'))
        source_moves = loading_lines.move_id
        receipt_moves = done.move_ids.filtered(lambda move: move.state == 'done')
        (source_moves | receipt_moves).check_access('read')
        (source_moves | receipt_moves).sorted('id').lock_for_update(allow_referencing=True)
        receipt_lines = receipt_moves.move_line_ids.filtered(lambda line: line.quantity > 0)
        (loading_lines | receipt_lines).check_access('read')
        (loading_lines | receipt_lines).sorted('id').lock_for_update(allow_referencing=True)
        (loading_lines | receipt_lines).invalidate_recordset()

        expected, received = defaultdict(float), defaultdict(float)
        by_unit = {}
        cargo, receipts = [], []
        for line in self.line_ids.sorted('id'):
            native = line.mg_internal_move_line_id
            if (native.state != 'done' or native.company_id != company
                    or native.location_id != load.location_id or native.location_dest_id != transit
                    or native.product_id != line.product_id or native.product_uom_id != line.uom_id
                    or native.product_uom_id.compare(native.quantity, line.quantity)
                    or native.move_id.origin_returned_move_id or native.move_id.sale_line_id or native.move_id.purchase_line_id):
                raise ValidationError(_('The original loading lines no longer match the order.'))
            key = (native.move_id.id, native.product_id.id, native.lot_id.id or 0,
                   native.result_package_id.id or 0, native.owner_id.id or 0)
            unit = native.product_id.uom_id
            quantity = self._mg_receipt_quantity(native, unit)
            expected[key] += quantity
            by_unit[key] = unit
            cargo.append([native.id, list(key), unit.id, quantity])

        for native in receipt_lines.sorted('id'):
            move = native.move_id
            origins = move.move_orig_ids
            if (len(origins) != 1 or origins not in source_moves
                    or move.sale_line_id or move.purchase_line_id or move.origin_returned_move_id
                    or native.company_id != company or move.company_id != company
                    or native.picking_id not in done or native.picking_id != move.picking_id
                    or native.location_id != transit or native.location_dest_id != destination
                    or move.location_id != transit or move.location_dest_id != destination
                    or native.package_id != native.result_package_id):
                raise ValidationError(_('A receipt line has no matching original loading, package or location.'))
            key = (origins.id, native.product_id.id, native.lot_id.id or 0,
                   native.package_id.id or 0, native.owner_id.id or 0)
            if key not in expected:
                raise ValidationError(_('A receipt line has no matching original loading, lot, package or owner.'))
            quantity = self._mg_receipt_quantity(native, by_unit[key])
            received[key] += quantity
            receipts.append([native.picking_id.id, native.id, list(key), by_unit[key].id, quantity])

        totals = []
        for key in sorted(expected):
            unit = by_unit[key]
            comparison = unit.compare(received[key], expected[key])
            if comparison > 0:
                raise ValidationError(_('The destination quantity exceeds the linked original loading.'))
            pending = 0 if comparison == 0 else expected[key] - received[key]
            totals.append([list(key), unit.id, expected[key], received[key], pending])
        status = 'matched' if all(not row[-1] for row in totals) else ('partial' if receipts else 'pending')
        return {
            'status': status, 'loading': load.id, 'root': root.id,
            'locations': [load.location_id.id, transit.id, destination.id],
            'chain': [[p.id, p.backorder_id.id or 0, p.state] for p in seen.sorted('id')],
            'cargo': cargo, 'receipts': receipts, 'totals': totals,
        }

    def _mg_receipt_quantity(self, line, target):
        if (not isfinite(line.quantity) or line.quantity <= 0
                or not line.product_uom_id._has_common_reference(target)):
            raise ValidationError(_('A stock line has an incompatible unit or quantity.'))
        return line.product_uom_id._compute_quantity(line.quantity, target, round=False)

    def action_mg_internal_receipt_history(self):
        self._mg_receipt_scope()
        return {'type': 'ir.actions.act_window', 'name': _('Destination receipt history'),
                'res_model': 'mg.internal.receipt.match', 'view_mode': 'list,form',
                'domain': [('order_id', '=', self.id)]}

    def action_mg_capture_internal_receipt(self):
        snap = self._mg_internal_receipt_snapshot()
        record = self.env['mg.internal.receipt.match']._mg_record(self, snap)
        return {'type': 'ir.actions.act_window', 'name': _('Destination receipt match'),
                'res_model': record._name, 'res_id': record.id, 'view_mode': 'form'}


class Match(models.Model):
    _name = 'mg.internal.receipt.match'
    _description = 'Internal Destination Receipt Match'
    _rec_name = 'create_date'
    _order = 'version desc, id desc'
    _check_company_auto = True

    order_id = fields.Many2one('mg.transport.order', required=True, readonly=True, check_company=True, ondelete='restrict')
    company_id = fields.Many2one(related='order_id.company_id', store=True, index=True)
    loading_id = fields.Many2one(related='order_id.mg_internal_loading_id')
    receiving_id = fields.Many2one(related='order_id.mg_internal_receiving_id')
    version = fields.Integer(required=True, readonly=True)
    snapshot = fields.Json(required=True, readonly=True)
    receipt_state = fields.Selection([('pending', 'No matched receipt'), ('partial', 'Partially matched'),
                                      ('matched', 'Fully matched quantities')], readonly=True, required=True)
    confirmed_by = fields.Many2one('res.users', readonly=True, ondelete='restrict')
    confirmed_at = fields.Datetime(readonly=True)
    summary = fields.Text(compute='_compute_summary')
    receipt_chain_ids = fields.Many2many('stock.picking', compute='_compute_receipt_chain', string='Original receipt and backorders')
    _unique_version = models.Constraint('UNIQUE(order_id, version)', 'Receipt evidence version already exists.')

    @api.depends('snapshot')
    def _compute_receipt_chain(self):
        for evidence in self:
            evidence.receipt_chain_ids = self.env['stock.picking'].search([
                ('id', 'in', [line[0] for line in (evidence.snapshot or {}).get('chain', [])])])

    @api.depends('snapshot')
    @api.depends_context('lang')
    def _compute_summary(self):
        for evidence in self:
            rows = []
            for key, uom_id, expected, received, pending in (evidence.snapshot or {}).get('totals', []):
                product = self.env['product.product'].browse(key[1])
                uom = self.env['uom.uom'].browse(uom_id)
                rows.append(self.env._('%(product)s [%(unit)s] loaded %(loaded)s; matched %(received)s; pending %(pending)s',
                    product=product.display_name, unit=uom.name, loaded=expected, received=received, pending=pending))
            evidence.summary = '\n'.join(rows)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Capture receipt evidence from its original transfer.'))

    def write(self, vals):
        raise AccessError(_('Receipt evidence history is read-only.'))

    @api.ondelete(at_uninstall=False)
    def _mg_keep_history(self):
        raise AccessError(_('Keep the original receipt match evidence.'))

    @api.model
    @api.private
    def _mg_record(self, order, snap):
        last = self.search([('order_id', '=', order.id)], limit=1)
        if last and last.snapshot == snap:
            return last
        clean = {key: val for key, val in self.env.context.items() if not key.startswith('default_')}
        return super(Match, self.with_context(clean)).create({
            'order_id': order.id, 'snapshot': snap, 'version': last.version + 1 if last else 1,
            'receipt_state': snap['status'],
        })

    def action_confirm_match(self):
        self.ensure_one()
        self.check_access('write')
        if (not self.env.user.has_group('mg_internal_receipt_match.group_destination_match_reviewer')
                or self.create_uid == self.env.user):
            raise AccessError(_('A different authorized receipt reviewer is required.'))
        current = self.order_id._mg_internal_receipt_snapshot()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        last = self.search([('order_id', '=', self.order_id.id)], limit=1)
        if last != self or current != self.snapshot or current['status'] == 'pending':
            raise ValidationError(_('Capture current, completed receipt lines before confirming a match.'))
        if self.confirmed_by:
            return True
        return super().write({'confirmed_by': self.env.uid, 'confirmed_at': fields.Datetime.now()})
