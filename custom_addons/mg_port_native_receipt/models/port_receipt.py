from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class PortReceiptEvidence(models.Model):
    _name = 'mg.port.receipt.evidence'
    _description = 'Native Port Warehouse Receipt Evidence'
    _rec_name = 'move_id'
    _check_company_auto = True
    _order = 'id desc'

    company_id = fields.Many2one(related='shipment_line_id.company_id', store=True, index=True)
    shipment_id = fields.Many2one(related='shipment_line_id.shipment_id', store=True, index=True)
    shipment_line_id = fields.Many2one(
        'mg.shipment.line', string='Shipment cargo line', required=True,
        check_company=True, ondelete='restrict', readonly=True, copy=False, index=True)
    move_id = fields.Many2one(
        'stock.move', string='Completed native receipt move', required=True,
        check_company=True, ondelete='restrict', readonly=True, copy=False, index=True)
    picking_id = fields.Many2one(related='move_id.picking_id', string='Native receipt')
    purchase_line_id = fields.Many2one(related='move_id.purchase_line_id', string='Purchase goods line')
    purchase_order_id = fields.Many2one(related='purchase_line_id.order_id', string='Purchase order')
    warehouse_id = fields.Many2one(
        'stock.warehouse', string='Port warehouse', readonly=True, required=True,
        check_company=True, ondelete='restrict', copy=False)
    receipt_quantity = fields.Float(string='Quantity recorded at receipt', readonly=True,
                                    digits='Product Unit of Measure', copy=False)
    receipt_uom_id = fields.Many2one('uom.uom', string='Shipment base unit', required=True,
                                     readonly=True, ondelete='restrict', copy=False)

    receipt_stage = fields.Selection([('stock_entry', 'Warehouse stock entry'),
                                      ('controlled_input', 'Controlled port intake, not stock availability')],
                                     default='stock_entry', required=True, readonly=True, copy=False)

    _unique_source = models.Constraint(
        'UNIQUE(move_id)', 'The completed native move is already attributed to a shipment.')

    @api.model
    def _mg_port_role(self):
        return all(self.env.user.has_group(group) for group in (
            'mg_logistics_core.group_logistics_manager',
            'stock.group_stock_user',
            'purchase.group_purchase_user',
        ))

    @api.model
    def _search(self, domain, *args, **kwargs):
        if not self.env.su and not self._mg_port_role():
            return super()._search([('id', '=', False)], *args, **kwargs)
        return super()._search(domain, *args, **kwargs)

    def _check_access(self, operation):
        if self and not self._mg_port_role():
            return self, lambda: AccessError(_('Port receipt evidence requires Logistics, Inventory and Purchase access.'))
        return super()._check_access(operation)

    @api.model
    @api.private
    def _mg_receipt_stage(self, warehouse, move):
        location = move.location_dest_id
        if (warehouse.lot_stock_id and location and location.usage == 'internal'
                and location.parent_path.startswith(warehouse.lot_stock_id.parent_path)):
            return 'stock_entry'
        return False

    @api.model
    def _mg_source_data(self, line, move):
        line.check_access('read')
        shipment = line.shipment_id
        shipment.check_access('read')
        move.check_access('read')
        picking = move.picking_id
        picking.check_access('read')
        purchase_line = move.purchase_line_id
        purchase_line.check_access('read')
        purchase = purchase_line.order_id
        purchase.check_access('read')
        if (not shipment.active or shipment.state == 'cancelled' or not picking or picking.state != 'done'
                or move.state != 'done' or move.origin_returned_move_id or not purchase_line
                or purchase.state != 'purchase' or purchase_line.display_type
                or purchase_line.product_id.type == 'service'
                or picking.picking_type_code != 'incoming' or move.location_id.usage != 'supplier'):
            raise ValidationError(_('Select a completed goods receipt from a confirmed purchase, not a return or transfer.'))
        warehouse = shipment.mg_port_warehouse_id
        warehouse.check_access('read')
        location = move.location_dest_id
        if (not warehouse or not self._mg_receipt_stage(warehouse, move)
                or any(item.location_dest_id != location for item in move.move_line_ids if item.quantity > 0)):
            raise ValidationError(_('The move must physically enter the configured port stock location.'))
        if (shipment.company_id not in self.env.companies
                or any(record.company_id != shipment.company_id for record in (
                    move, picking, purchase, warehouse, location))
                or move.product_id != line.product_id or purchase_line.product_id != line.product_id
                or not move.product_uom._has_common_reference(line.uom_id)):
            raise ValidationError(_('Company, goods and unit must match the source receipt and shipment line.'))
        if not isfinite(move.quantity) or move.quantity <= 0:
            raise ValidationError(_('The native completed quantity must be positive.'))
        quantity = move.product_uom._compute_quantity(move.quantity, line.uom_id, round=False)
        if not isfinite(quantity) or line.uom_id.compare(quantity, 0) <= 0:
            raise ValidationError(_('Receipt quantity is not representable in the shipment unit.'))
        return warehouse, quantity

    @api.model_create_multi
    def create(self, vals_list):
        if not self._mg_port_role():
            raise AccessError(_('Port receipt evidence requires Logistics, Inventory and Purchase access.'))
        sources = []
        for vals in vals_list:
            if set(vals) - {'shipment_line_id', 'move_id'}:
                raise AccessError(_('Only the shipment line and the native receipt move may be provided.'))
            if any(type(vals.get(key)) is not int or vals[key] <= 0 for key in ('shipment_line_id', 'move_id')):
                raise ValidationError(_('The shipment line and completed move are required.'))
            line = self.env['mg.shipment.line'].browse(vals['shipment_line_id']).exists()
            move = self.env['stock.move'].browse(vals['move_id']).exists()
            if not line or not move:
                raise ValidationError(_('The shipment line and completed move are required.'))
            line.check_access('read')
            move.check_access('read')
            sources.append((line, move))
        shipments = self.env['mg.shipment'].browse(sorted({line.shipment_id.id for line, move in sources}))
        shipments._lock_operations()
        # Child-only inserts must update the shared parent revision so stale snapshots retry.
        shipments._touch_operation_revision()
        stock_moves = self.env['stock.move'].browse(sorted({move.id for line, move in sources}))
        stock_moves.lock_for_update(allow_referencing=True)
        stock_moves.invalidate_recordset()
        existing = self.search([('shipment_line_id', 'in', [line.id for line, move in sources])])
        totals = {}
        seen = set()
        for receipt in existing:
            totals[receipt.shipment_line_id.id] = totals.get(receipt.shipment_line_id.id, 0.0) + receipt.receipt_quantity
        rows = []
        for line, move in sources:
            warehouse, quantity = self._mg_source_data(line, move)
            if move.id in seen or self.search_count([('move_id', '=', move.id)], limit=1):
                raise ValidationError(_('This native receipt move is already linked.'))
            seen.add(move.id)
            totals[line.id] = totals.get(line.id, 0.0) + quantity
            if line.uom_id.compare(totals[line.id], line.quantity) > 0:
                raise ValidationError(_('Linked receipt quantity exceeds the shipment cargo allocation.'))
            rows.append({'shipment_line_id': line.id, 'move_id': move.id,
                         'warehouse_id': warehouse.id, 'receipt_uom_id': line.uom_id.id,
                         'receipt_quantity': quantity, 'receipt_stage': self._mg_receipt_stage(warehouse, move)})
        safe = {key: value for key, value in self.env.context.items() if not key.startswith('default_')}
        return super(PortReceiptEvidence, self.with_context(safe)).create(rows)

    def write(self, vals):
        if vals:
            raise AccessError(_('Native receipt evidence is immutable.'))
        return super().write(vals)


class Shipment(models.Model):
    _inherit = 'mg.shipment'

    mg_port_warehouse_id = fields.Many2one(
        'stock.warehouse', string='Company port warehouse', check_company=True, ondelete='restrict')
    mg_port_receipt_ids = fields.One2many('mg.port.receipt.evidence', 'shipment_id', string='Native port receipts')

    @api.model
    def _mg_check_warehouse_setting(self, warehouse_ids):
        if not self.env.su and not all(self.env.user.has_group(group) for group in (
                'mg_logistics_core.group_logistics_manager', 'stock.group_stock_user')):
            raise AccessError(_('Configuring a port warehouse requires Logistics management and Inventory access.'))
        self.env['stock.warehouse'].browse(list(warehouse_ids)).check_access('read')

    @api.model_create_multi
    def create(self, vals_list):
        field_name = 'mg_port_warehouse_id'
        default = self.env.context.get('default_' + field_name)
        if default is not None or any(field_name in vals for vals in vals_list):
            self._mg_check_warehouse_setting({vals.get(field_name, default) for vals in vals_list} - {None, False})
        return super().create(vals_list)

    def write(self, vals):
        if 'mg_port_warehouse_id' in vals:
            self._mg_check_warehouse_setting({vals['mg_port_warehouse_id']} - {None, False})
            self._lock_operations()
            # Check existence independently of receipt-level read privileges; do not expose any details.
            linked = self.env['mg.port.receipt.evidence'].sudo().search_count(
                [('shipment_id', 'in', self.ids)], limit=1)
            if linked:
                raise UserError(_('The port warehouse is locked after a native receipt is linked.'))
            self._touch_operation_revision()
        return super().write(vals)

    def action_open_native_port_receipts(self):
        self.ensure_one()
        self.check_access('read')
        if not self.env['mg.port.receipt.evidence']._mg_port_role():
            raise AccessError(_('Port receipt evidence requires Logistics, Inventory and Purchase access.'))
        return {'type': 'ir.actions.act_window', 'name': _('Native port receipts'),
                'res_model': 'mg.port.receipt.evidence', 'view_mode': 'list,form',
                'domain': [('shipment_id', '=', self.id)],
                'context': {'mg_receipt_shipment_filter': self.id}}


class ShipmentLine(models.Model):
    _inherit = 'mg.shipment.line'

    def write(self, vals):
        if {'product_id', 'quantity', 'uom_id', 'shipment_id'} & vals.keys():
            self.shipment_id._lock_operations()
            linked = self.env['mg.port.receipt.evidence'].sudo().search_count(
                [('shipment_line_id', 'in', self.ids)], limit=1)
            if linked:
                raise UserError(_('Cargo allocation is locked after native receipt evidence is linked.'))
        return super().write(vals)
