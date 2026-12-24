from collections import defaultdict

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import formatLang


class MaintenanceMaterials(models.Model):
    _inherit = "maintenance.request"

    mg_material_balance = fields.Text(
        string="Issued and returned spare parts",
        compute="_compute_mg_material_balance",
        compute_sudo=False,
        groups="stock.group_stock_user",
        help="Live quantity reconciliation from the original stock movements. "
             "It does not determine accounting or authorize closure.",
    )

    @api.depends_context("uid", "company", "lang")
    @api.depends(
        "mg_issue_id", "mg_ship_id.stock_location_id", "company_id",
        "mg_issue_id.move_line_ids.quantity", "mg_issue_id.move_line_ids.state",
        "mg_issue_id.move_ids.returned_move_ids.state",
        "mg_issue_id.move_ids.returned_move_ids.move_line_ids.quantity",
        "mg_issue_id.move_ids.returned_move_ids.move_line_ids.lot_id",
        "mg_issue_id.move_ids.returned_move_ids.move_line_ids.location_id",
        "mg_issue_id.move_ids.returned_move_ids.move_line_ids.location_dest_id",
        "mg_issue_id.move_ids.returned_move_ids.returned_move_ids.state",
    )
    def _compute_mg_material_balance(self):
        for row in self:
            row.mg_material_balance = False
            if not row.mg_issue_id:
                continue
            try:
                row._check_issue()
                quantities = row._mg_material_quantities()
                row.mg_material_balance = "\n".join(
                    _("%(part)s: %(issued)s issued, %(returned)s returned, %(net)s net %(unit)s",
                      part=part, issued=formatLang(self.env, issued, dp="Product Unit"),
                      returned=formatLang(self.env, returned, dp="Product Unit"),
                      net=formatLang(self.env, net, dp="Product Unit"), unit=unit)
                    for part, issued, returned, net, unit in quantities
                )
            except AccessError:
                row.mg_material_balance = _("Complete reconciliation is not available with these stock permissions.")
            except ValidationError:
                row.mg_material_balance = _("Reconciliation requires review of the original issue and linked returns. No net quantity is shown.")

    def _mg_complete_stock_records(self, records, canonical):
        # Elevated reads are only used internally to detect omissions, never for displayed data.
        if set(records.ids) != set(canonical.ids):
            raise AccessError(_("Complete stock access is required."))
        records.check_access("read")

    def _mg_material_quantities(self):
        self.ensure_one()
        issue = self.mg_issue_id
        line_model = self.env["stock.move.line"]
        move_model = self.env["stock.move"]
        issue_domain = [("picking_id", "=", issue.id)]
        issue_lines = line_model.search(issue_domain, order="id")
        self._mg_complete_stock_records(issue_lines, line_model.sudo().search(issue_domain))
        moves = issue_lines.move_id
        moves.check_access("read")
        return_domain = [("origin_returned_move_id", "in", moves.ids), ("state", "=", "done")]
        returns = move_model.search(return_domain, order="id")
        self._mg_complete_stock_records(returns, move_model.sudo().search(return_domain))
        return_lines_domain = [("move_id", "in", returns.ids)]
        lines = line_model.search(return_lines_domain, order="id")
        self._mg_complete_stock_records(lines, line_model.sudo().search(return_lines_domain))
        reversal_domain = [("origin_returned_move_id", "in", returns.ids), ("state", "=", "done")]
        reversals = move_model.search(reversal_domain)
        self._mg_complete_stock_records(reversals, move_model.sudo().search(reversal_domain))
        if reversals:
            raise ValidationError(_("A completed reversal of a return requires a separate stock review."))

        # Keep separate buckets for each original move, lot and exact pair of stock locations.
        issued, returned = defaultdict(float), defaultdict(float)
        for line in issue_lines:
            key = (line.move_id, line.lot_id, line.location_id, line.location_dest_id)
            issued[key] += line.product_uom_id._compute_quantity(
                line.quantity, line.product_id.uom_id, round=False
            )
        if set(lines.move_id.ids) != set(returns.ids):
            raise ValidationError(_("A completed return is missing its movement details."))
        for line in lines:
            source_move = line.move_id.origin_returned_move_id
            key = (source_move, line.lot_id, line.location_dest_id, line.location_id)
            if (key not in issued or line.product_id != source_move.product_id
                    or line.company_id != self.company_id or line.move_id.company_id != self.company_id
                    or line.owner_id or line.is_inventory or line.quantity <= 0):
                raise ValidationError(_("A completed return does not match the original issue details."))
            returned[key] += line.product_uom_id._compute_quantity(
                line.quantity, line.product_id.uom_id, round=False
            )
        result = []
        for key, quantity in issued.items():
            move, lot, _source, _destination = key
            unit = move.product_id.uom_id
            net = quantity - returned[key]
            if unit.compare(returned[key], quantity) > 0:
                raise ValidationError(_("The returned quantity exceeds the issued quantity."))
            part = move.product_id.display_name
            if lot:
                part = _("%(product)s / %(lot)s", product=part, lot=lot.name)
            result.append((part, quantity, returned[key], 0.0 if unit.is_zero(net) else net, unit.display_name))
        return result
