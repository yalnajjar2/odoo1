import math
from odoo import api, fields, models, _
from odoo.exceptions import ValidationError


class SupplyLine(models.Model):
    _inherit = 'purchase.order.line'

    mg_posted_qty = fields.Float(string='صافي المفوتر المرحّل', compute='_compute_match')
    mg_receipt_gap = fields.Float(string='المستلم ناقص المرحّل', compute='_compute_match')

    def _posted_quantity(self):
        self.ensure_one()
        # Aggregate only on an authorized order line. Never return hidden invoice details.
        self.check_access('read')
        total = 0.0
        for item in self.sudo().invoice_lines:
            move = item.move_id
            if move.state != 'posted' or move.move_type not in ('in_invoice', 'in_refund'):
                continue
            if move.company_id != self.company_id or item.product_uom_id != self.product_uom_id:
                raise ValidationError(_('راجع الشركة ووحدة القياس في بنود الفواتير المرتبطة.'))
            total += item.quantity if move.move_type == 'in_invoice' else -item.quantity
        return total

    @api.depends('qty_received', 'order_id.mg_supply_id', 'invoice_lines.quantity', 'invoice_lines.move_id.state')
    def _compute_match(self):
        for line in self:
            marine = line.order_id.mg_supply_id and not line.display_type
            line.mg_posted_qty = line._posted_quantity() if marine else 0
            line.mg_receipt_gap = line.qty_received - line.mg_posted_qty if marine else 0


class MarineBill(models.Model):
    _inherit = 'account.move'

    def _post(self, soft=True):
        bills = self.filtered(lambda m: m.move_type in ('in_invoice', 'in_refund'))
        lines = bills.invoice_line_ids.filtered(lambda l: l.purchase_line_id.order_id.mg_supply_id)
        if not lines:
            return super()._post(soft=soft)
        sources = lines.purchase_line_id
        sources.check_access('read')
        # Shared serialization point with receipts and other bills, including retries.
        sources.lock_for_update()
        with self.env.cr.savepoint():
            posted = super()._post(soft=soft)
            affected = lines.filtered(lambda l: l.move_id in posted and l.move_id.state == 'posted')
            for item in affected:
                line = item.purchase_line_id
                order = line.order_id
                move = item.move_id
                if (order.state != 'purchase' or order.mg_supply_id.sudo().winner_id.id != order.id
                        or move.company_id != order.company_id or move.currency_id != order.currency_id
                        or move.commercial_partner_id != order.partner_id.commercial_partner_id
                        or item.product_id != line.product_id or item.product_uom_id != line.product_uom_id
                        or item.price_unit != line.price_unit or item.discount != line.discount
                        or set(item.tax_ids.ids) != set(line.tax_ids.ids)
                        or not math.isfinite(item.quantity) or item.quantity <= 0):
                    raise ValidationError(_('لا يطابق بند الفاتورة عرض الإمداد المعتمد. راجع المورد والصنف والكمية والوحدة والعملة والسعر والخصم والضرائب.'))
            for line in affected.purchase_line_id:
                # Touch only the authorized source timestamp to invalidate stale snapshots.
                line.sudo().write({"write_date": fields.Datetime.now()})
                net = line._posted_quantity()
                # A return after billing can require multiple partial credits.
                new_bills = affected.filtered(lambda item: item.purchase_line_id == line
                                              and item.move_id.move_type == 'in_invoice')
                ceiling = min(line.product_qty, line.qty_received)
                if not math.isfinite(net) or net < 0 or (new_bills and net > ceiling and not
                        math.isclose(net, ceiling, rel_tol=0, abs_tol=math.ulp(ceiling))):
                    raise ValidationError(_('يجب أن يقع صافي الكمية المرحّلة بين صفر والكمية المطلوبة والمستلمة فعليًا.'))
            return posted
