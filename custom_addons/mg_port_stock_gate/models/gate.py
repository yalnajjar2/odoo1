from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class Warehouse(models.Model):
    _inherit = 'stock.warehouse'

    mg_port_control_input = fields.Boolean(
        string='Control port input release', copy=False, groups='stock.group_stock_manager')

    @api.constrains('mg_port_control_input', 'reception_steps', 'wh_input_stock_loc_id', 'lot_stock_id')
    def _check_mg_port_input(self):
        for wh in self.filtered('mg_port_control_input'):
            wh._mg_check_input_topology()

    def _mg_check_input_topology(self):
        self.ensure_one()
        inbound, stock = self.wh_input_stock_loc_id, self.lot_stock_id
        if (self.reception_steps != 'two_steps' or not inbound or not stock
                or inbound.usage != 'internal' or stock.usage != 'internal'
                or inbound.company_id != self.company_id or stock.company_id != self.company_id
                or inbound.parent_path.startswith(stock.parent_path)
                or stock.parent_path.startswith(inbound.parent_path)):
            raise ValidationError(_('Controlled port Input requires separate internal locations and native two-step receipt.'))


class Move(models.Model):
    _inherit = 'stock.move'

    mg_port_allocation_id = fields.Many2one('mg.port.goods.allocation', string='Port goods allocation',
                                           check_company=True, ondelete='restrict', copy=False)
    mg_port_release_id = fields.Many2one('mg.port.documentary.release', string='Port documentary verification',
                                        check_company=True, ondelete='restrict', copy=False)

    _mg_binding_fields = frozenset({'mg_port_allocation_id', 'mg_port_release_id'})
    _unique_putaway_allocation = models.Constraint(
        "UNIQUE(mg_port_allocation_id)", "A port allocation can be bound to only one native put-away move.")

    @api.model_create_multi
    def create(self, vals_list):
        if any(self._mg_binding_fields & vals.keys() for vals in vals_list) or any(
            'default_' + name in self.env.context for name in self._mg_binding_fields
        ):
            raise AccessError(_('Bind port evidence only after the native put-away move is created.'))
        return super().create(vals_list)

    def write(self, vals):
        if self._mg_binding_fields & vals.keys():
            if not all(self.env.user.has_group(g) for g in (
                'stock.group_stock_manager', 'purchase.group_purchase_user',
                'mg_logistics_core.group_logistics_manager',
            )):
                raise AccessError(_('Only authorized Inventory, Purchase and Logistics management can bind port evidence.'))
            if any(move.state in ('done', 'cancel') for move in self):
                raise AccessError(_('A completed port evidence binding cannot be edited.'))
            for model, field in (('mg.port.goods.allocation', 'mg_port_allocation_id'),
                                 ('mg.port.documentary.release', 'mg_port_release_id')):
                if vals.get(field):
                    self.env[model].browse(vals[field]).check_access('read')
        return super().write(vals)

    @api.model
    def _mg_package_quantities(self, lines, incoming, uom):
        quantities = defaultdict(float)
        for line in lines.filtered(lambda l: l.quantity > 0):
            package = line.result_package_id if incoming else line.package_id
            key = (line.lot_id.id, package.id, line.owner_id.id)
            quantities[key] += line.product_uom_id._compute_quantity(line.quantity, uom, round=False)
        return quantities

    def _mg_check_port_putaway(self, wh):
        self.ensure_one()
        wh._mg_check_input_topology()
        failure = _('Port Input requires one complete native receipt, matching cargo and effective documentary verification.')
        # Inspect only evidence bound to this native operation; return no private data.
        move = self.sudo()
        incoming = move.move_orig_ids
        allocation = move.mg_port_allocation_id
        release = move.mg_port_release_id
        if not (allocation and release and len(incoming) == 1
                and self.company_id == wh.company_id
                and move.picking_type_id == wh.store_type_id
                and move.location_id == wh.wh_input_stock_loc_id
                and move.location_dest_id == wh.lot_stock_id
                and incoming.state == 'done' and incoming.company_id == wh.company_id
                and incoming.picking_type_id == wh.in_type_id
                and incoming.location_id.usage == 'supplier'
                and incoming.location_dest_id == wh.wh_input_stock_loc_id
                and not (move.origin_returned_move_id or incoming.origin_returned_move_id)
                and incoming.move_dest_ids == move
                and incoming.purchase_line_id == allocation.purchase_line_id
                and allocation.purchase_line_id.order_id.state == 'purchase'
                and allocation.shipment_id == release.shipment_id
                and release.leg_id == allocation.shipment_id.leg_ids.filtered(
                    lambda leg: leg.mode == "sea" and leg.destination_id == allocation.shipment_id.destination_id)
                and release.port_id == allocation.shipment_id.destination_id
                and allocation.shipment_id.company_id == wh.company_id
                and allocation.shipment_id.mg_port_warehouse_id == wh
                and move.product_id == incoming.product_id == allocation.shipment_line_id.product_id):
            raise ValidationError(failure)
        release.shipment_id.lock_for_update(allow_referencing=True)
        release.invalidate_recordset()
        if not release.effective:
            raise ValidationError(failure)
        stock_lines = move.move_line_ids.filtered(lambda l: l.quantity > 0)
        receipt_lines = incoming.move_line_ids.filtered(lambda l: l.quantity > 0)
        if not stock_lines or not receipt_lines or any(
            l.location_id != move.location_id or l.location_dest_id != move.location_dest_id for l in stock_lines
        ) or any(l.location_dest_id != incoming.location_dest_id for l in receipt_lines):
            raise ValidationError(failure)
        uom = allocation.purchase_uom_id
        received = self._mg_package_quantities(receipt_lines, True, uom)
        putting = self._mg_package_quantities(stock_lines, False, uom)
        if (received.keys() != putting.keys()
                or any(uom.compare(received[key], putting[key]) for key in received)
                or uom.compare(sum(putting.values()), allocation.quantity) != 0):
            raise ValidationError(_('The pilot requires the full allocation and identical lots, packages and ownership.'))


class MoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _action_done(self):
        active_lines = self.filtered(lambda l: l.quantity > 0)
        controlled = self.env['stock.warehouse'].sudo().with_context(active_test=False).search([
            ('company_id', 'in', active_lines.company_id.ids), ('mg_port_control_input', '=', True),
        ]) if active_lines else self.env['stock.warehouse']
        checked = set()
        for line in active_lines:
            for wh in controlled.filtered(lambda w: w.company_id == line.company_id):
                if line.move_id.picking_type_id == wh.in_type_id:
                    wh._mg_check_input_topology()
                    if line.location_id.usage != 'supplier' or line.location_dest_id != wh.wh_input_stock_loc_id:
                        raise ValidationError(_('Controlled port receipts must enter native Input.'))
                if not line.location_id.parent_path.startswith(wh.wh_input_stock_loc_id.parent_path):
                    continue
                if not line.move_id:
                    raise ValidationError(_('Port Input requires a linked native put-away move.'))
                key = (wh.id, line.move_id.id)
                if key not in checked:
                    line.move_id._mg_check_port_putaway(wh)
                    checked.add(key)
        return super()._action_done()
