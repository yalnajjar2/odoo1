from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class PurchaseLine(models.Model):
    _inherit = 'purchase.order.line'

    mg_goods_allocation_revision = fields.Integer(default=0, copy=False, readonly=True)

    def _mg_touch_goods_allocation(self):
        for line in self:
            super(PurchaseLine, line).write({
                'mg_goods_allocation_revision': line.mg_goods_allocation_revision + 1,
            })
        self.flush_recordset(['mg_goods_allocation_revision'])

    def write(self, vals):
        if 'mg_goods_allocation_revision' in vals:
            raise AccessError(_('Allocation revision is system-controlled.'))
        if {'order_id', 'product_id', 'product_qty', 'product_uom_id', 'display_type'} & vals.keys():
            self.check_access('write')
            self.sorted('id').lock_for_update()
            # Existence only; native purchase rights must not reveal shipment allocations.
            if self.env['mg.port.goods.allocation'].sudo().search_count([('purchase_line_id', 'in', self.ids)], limit=1):
                raise UserError(_('A purchase line with allocations cannot change goods, quantity or unit.'))
        return super().write(vals)

    @api.model_create_multi
    def create(self, vals_list):
        if 'default_mg_goods_allocation_revision' in self.env.context or any(
            'mg_goods_allocation_revision' in values for values in vals_list
        ):
            raise AccessError(_('Allocation revision is system-controlled.'))
        return super().create(vals_list)


class ShipmentLine(models.Model):
    _inherit = 'mg.shipment.line'

    def write(self, vals):
        if {'product_id', 'quantity', 'uom_id', 'shipment_id'} & vals.keys():
            self.shipment_id._lock_operations()
            if self.env['mg.port.goods.allocation'].sudo().search_count([('shipment_line_id', 'in', self.ids)], limit=1):
                raise UserError(_('An allocated shipment line cannot change goods, quantity or unit.'))
        return super().write(vals)


class Allocation(models.Model):
    _name = 'mg.port.goods.allocation'
    _description = 'Port Purchase Goods Allocation'
    _rec_name = 'shipment_line_id'
    _check_company_auto = True

    shipment_line_id = fields.Many2one('mg.shipment.line', required=True, check_company=True, ondelete='restrict',
                                       string='Shipment cargo line', index=True, readonly=True, copy=False)
    shipment_id = fields.Many2one(related='shipment_line_id.shipment_id', store=True, index=True)
    company_id = fields.Many2one(related='shipment_line_id.company_id', store=True, index=True)
    purchase_line_id = fields.Many2one('purchase.order.line', required=True, check_company=True, ondelete='restrict',
                                       string='Purchase goods line', index=True, readonly=True, copy=False)
    purchase_uom_id = fields.Many2one(related='purchase_line_id.product_uom_id', string='Purchase unit')
    quantity = fields.Float(required=True, digits='Product Unit of Measure', string='Quantity in purchase unit',
                            readonly=True, copy=False)

    _pair_unique = models.Constraint('UNIQUE(shipment_line_id, purchase_line_id)', 'This purchase line is already allocated to this cargo line.')

    @api.model
    def _mg_allocation_role(self):
        return self.env['mg.port.receipt.evidence']._mg_port_role() and self.env.user.has_group(
            'purchase.group_purchase_manager')

    @api.model
    def _search(self, domain, *args, **kwargs):
        if not self.env.su and not self._mg_allocation_role():
            domain = [('id', '=', False)]
        return super()._search(domain, *args, **kwargs)

    def _check_access(self, operation):
        if self and not self._mg_allocation_role():
            return self, lambda: AccessError(_('Allocations require Logistics, Inventory and Purchase management access.'))
        return super()._check_access(operation)

    @api.model_create_multi
    def create(self, vals_list):
        if not self._mg_allocation_role():
            raise AccessError(_('Allocations require Logistics, Inventory and Purchase management access.'))
        keys = {'shipment_line_id', 'purchase_line_id', 'quantity'}
        if any(set(values) != keys for values in vals_list):
            raise ValidationError(_('Only the purchase line, shipment line and quantity may be supplied.'))
        sources = []
        for values in vals_list:
            if any(type(values[key]) is not int or values[key] <= 0
                   for key in ('shipment_line_id', 'purchase_line_id')):
                raise ValidationError(_('Select valid purchase and shipment lines.'))
            cargo = self.env['mg.shipment.line'].browse(values['shipment_line_id']).exists()
            po = self.env['purchase.order.line'].browse(values['purchase_line_id']).exists()
            if not cargo or not po:
                raise ValidationError(_('Select valid purchase and shipment lines.'))
            cargo.check_access('read')
            po.check_access('write')
            sources.append((cargo, po, values['quantity']))
        cargos = self.env['mg.shipment.line'].browse(sorted({c.id for c, _, _ in sources}))
        purchases = self.env['purchase.order.line'].browse(sorted({p.id for _, p, _ in sources}))
        parents = cargos.shipment_id.sorted('id')
        parents._lock_operations()
        purchases.sorted('id').lock_for_update()
        purchases.invalidate_recordset()
        native_orders = purchases.order_id.sorted('id')
        native_orders.check_access('read')
        native_orders.lock_for_update()
        native_orders.invalidate_recordset(['state'])
        prior = self.search(['|', ('shipment_line_id', 'in', cargos.ids), ('purchase_line_id', 'in', purchases.ids)])
        po_totals, cargo_totals = {}, {}
        seen = set()
        for allocation in prior:
            line, cargo = allocation.purchase_line_id, allocation.shipment_line_id
            po_totals[line.id] = po_totals.get(line.id, 0) + allocation.quantity
            cargo_totals[cargo.id] = cargo_totals.get(cargo.id, 0) + line.product_uom_id._compute_quantity(
                allocation.quantity, cargo.uom_id, round=False)
            seen.add((cargo.id, line.id))
        for cargo, line, qty in sources:
            shipment = cargo.shipment_id
            if (not shipment.active or shipment.state not in ('draft', 'planned', 'in_transit')
                or not shipment.leg_ids.filtered(lambda leg: leg.mode == 'sea')
                or line.order_id.state != 'purchase' or not line.product_id or line.display_type
                or line.product_id.type == 'service' or line.product_id != cargo.product_id
                or cargo.company_id not in self.env.companies or cargo.company_id != line.company_id
                or not line.product_uom_id._has_common_reference(cargo.uom_id)):
                raise ValidationError(_('Use confirmed goods from the same company, product and compatible unit on an open sea shipment.'))
            if type(qty) not in (int, float) or not isfinite(qty) or line.product_uom_id.compare(qty, 0) <= 0:
                raise ValidationError(_('Allocation quantity must be positive.'))
            if (cargo.id, line.id) in seen:
                raise ValidationError(_('This purchase line is already allocated to this cargo line.'))
            if self.env['mg.port.receipt.evidence'].search_count([
                    '|', ('shipment_line_id', '=', cargo.id), ('move_id.purchase_line_id', '=', line.id)], limit=1):
                raise ValidationError(_('Legacy receipt evidence cannot be retroactively allocated.'))
            seen.add((cargo.id, line.id))
            po_totals[line.id] = po_totals.get(line.id, 0) + qty
            cargo_totals[cargo.id] = cargo_totals.get(cargo.id, 0) + line.product_uom_id._compute_quantity(qty, cargo.uom_id, round=False)
            if line.product_uom_id.compare(po_totals[line.id], line.product_qty) > 0 or cargo.uom_id.compare(cargo_totals[cargo.id], cargo.quantity) > 0:
                raise ValidationError(_('Allocation exceeds the native purchase or shipment cargo quantity.'))
        parents._touch_operation_revision()
        purchases._mg_touch_goods_allocation()
        safe = {key: value for key, value in self.env.context.items() if not key.startswith('default_')}
        return super(Allocation, self.with_context(safe)).create(vals_list)

    def write(self, vals):
        raise AccessError(_('Purchase allocation evidence is immutable.'))

    def unlink(self):
        raise AccessError(_('Purchase allocation evidence is immutable.'))


class PortReceipt(models.Model):
    _inherit = 'mg.port.receipt.evidence'

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            receipts = super().create(vals_list)
            purchases = receipts.purchase_line_id.sorted('id')
            purchases.lock_for_update()
            # Native receipt already checked source/company/roles; bump only this serialization marker.
            purchases.sudo()._mg_touch_goods_allocation()
            for cargo in receipts.shipment_line_id:
                # Narrow elevation after native receipt access and company validation, only for bound checks.
                allocations = self.env['mg.port.goods.allocation'].sudo().search([('shipment_line_id', '=', cargo.id)])
                for po in receipts.filtered(lambda r: r.shipment_line_id == cargo).purchase_line_id:
                    allocation = allocations.filtered(lambda a: a.purchase_line_id.id == po.id)
                    if not allocation and not allocations and not self.env['mg.port.goods.allocation'].sudo().search_count(
                        [('purchase_line_id', '=', po.id)], limit=1
                    ):
                        continue
                    if not allocation:
                        raise ValidationError(_('The purchase source is not allocated to this shipment line.'))
                    limit = po.product_uom_id._compute_quantity(allocation.quantity, cargo.uom_id, round=False)
                    old_and_new = self.search([
                        ('shipment_line_id', '=', cargo.id), ('move_id.purchase_line_id', '=', po.id)])
                    if cargo.uom_id.compare(sum(old_and_new.mapped('receipt_quantity')), limit) > 0:
                        raise ValidationError(_('The native receipts exceed this purchase allocation.'))
        return receipts
