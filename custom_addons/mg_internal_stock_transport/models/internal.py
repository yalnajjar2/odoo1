from math import isfinite

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class TransportOrder(models.Model):
    _inherit = 'mg.transport.order'

    mg_internal_loading_id = fields.Many2one('stock.picking', string='Internal loading transfer',
        readonly=True, copy=False, check_company=True, ondelete='restrict', index=True)
    mg_internal_receiving_id = fields.Many2one('stock.picking', string='Destination warehouse receipt',
        readonly=True, copy=False, check_company=True, ondelete='restrict')
    mg_internal_origin_id = fields.Many2one('stock.warehouse', string='Loading warehouse',
        readonly=True, copy=False, check_company=True, ondelete='restrict')
    mg_internal_destination_id = fields.Many2one('stock.warehouse', string='Destination warehouse',
        readonly=True, copy=False, check_company=True, ondelete='restrict')
    mg_internal_origin_address = fields.Text(string='Loading warehouse address', readonly=True, copy=False)
    mg_internal_destination_address = fields.Text(string='Destination warehouse address', readonly=True, copy=False)

    _internal_fields = frozenset({'mg_internal_loading_id', 'mg_internal_receiving_id', 'mg_internal_origin_id',
        'mg_internal_destination_id', 'mg_internal_origin_address', 'mg_internal_destination_address'})
    _unique_internal_loading = models.Constraint(
        'UNIQUE(mg_internal_loading_id)', 'An internal transfer can only source one transport draft.')

    @api.constrains('route_id', 'mg_loading_picking_id', 'mg_internal_loading_id')
    def _check_location_basis(self):
        internal = self.filtered('mg_internal_loading_id')
        regular = self - internal
        if regular:
            super(TransportOrder, regular)._check_location_basis()
        if internal.filtered(lambda o: o.route_id or o.mg_loading_picking_id or o.mg_sale_order_id or o.invoice_id):
            raise ValidationError(_('An internal transfer cannot use a sales document, invoice or predefined route.'))

    @api.model_create_multi
    def create(self, vals_list):
        if any(self._internal_fields & vals.keys() for vals in vals_list) or any(
            'default_' + key in self.env.context for key in self._internal_fields
        ):
            raise AccessError(_('Create the internal transport draft from its native loading transfer.'))
        return super().create(vals_list)

    def write(self, vals):
        if self._internal_fields & vals.keys() or (vals and self.filtered('mg_internal_loading_id')):
            raise AccessError(_('The internal transport draft retains its original source and is read-only.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_internal_drafts(self):
        if self.filtered('mg_internal_loading_id'):
            raise UserError(_('Keep the transport draft with the native internal transfer.'))

    def _check_loading_financial_gate(self):
        if self.filtered('mg_internal_loading_id'):
            raise UserError(_('The pilot internal transport draft cannot enter a commercial approval.'))
        return super()._check_loading_financial_gate()

    def _require_approved(self):
        if self.filtered('mg_internal_loading_id'):
            raise UserError(_('The pilot internal transport draft cannot be dispatched.'))
        return super()._require_approved()


class TransportLine(models.Model):
    _inherit = 'mg.transport.order.line'

    mg_internal_move_line_id = fields.Many2one('stock.move.line', string='Actual stock loading line',
        readonly=True, copy=False, check_company=True, ondelete='restrict', index=True)
    mg_internal_lot_id = fields.Many2one(related='mg_internal_move_line_id.lot_id', compute_sudo=False,
                                        string='Stock lot')
    mg_internal_package_id = fields.Many2one(related='mg_internal_move_line_id.result_package_id',
                                            compute_sudo=False, string='Loaded package')
    mg_internal_mass_state = fields.Selection([('verified', 'Executed weight unit'), ('unknown', 'No measured weight')],
                                               readonly=True, copy=False, string='Internal weight basis')

    @api.model_create_multi
    def create(self, vals_list):
        fields_owned = {'mg_internal_move_line_id', 'mg_internal_mass_state'}
        if any(fields_owned & v.keys() for v in vals_list) or any(
            'default_' + key in self.env.context for key in fields_owned
        ):
            raise AccessError(_('Internal cargo lines come from the original transfer.'))
        return super().create(vals_list)

    @api.constrains('order_id', 'mg_internal_move_line_id')
    def _mg_check_internal_link(self):
        for line in self:
            if bool(line.order_id.mg_internal_loading_id) != bool(line.mg_internal_move_line_id):
                raise ValidationError(_('Internal cargo lines come from the original transfer.'))

    def write(self, vals):
        if {'mg_internal_move_line_id', 'mg_internal_mass_state'} & vals.keys() or (
            vals and self.order_id.filtered('mg_internal_loading_id')
        ):
            raise AccessError(_('Internal cargo lines come from the original transfer.'))
        return super().write(vals)

    @api.ondelete(at_uninstall=False)
    def _keep_internal_lines(self):
        if self.order_id.filtered('mg_internal_loading_id'):
            raise UserError(_('Keep the transport draft with the native internal transfer.'))


class Picking(models.Model):
    _inherit = 'stock.picking'

    def _mg_internal_scope(self):
        self.ensure_one()
        if not all(self.env.user.has_group(group) for group in (
                'mg_land_transport.group_transport_manager', 'stock.group_stock_user')):
            raise AccessError(_('Internal transport drafts require Transport management and Inventory access.'))
        self.check_access('read')

    def _mg_internal_candidates(self):
        self.ensure_one()
        company = self.company_id
        transit = self.location_dest_id
        source = self.location_id
        moves = self.move_ids.filtered(lambda m: m.state == 'done' and m.quantity > 0)
        moves.check_access('read')
        details = moves.move_line_ids.filtered(lambda l: l.quantity > 0)
        details.check_access('read')
        if (not company or company not in self.env.companies or self.picking_type_code != 'internal'
                or self.state != 'done' or self.sale_id or source.company_id != company or source.usage != 'internal'
                or transit.company_id != company or transit.usage != 'transit' or not moves or not details
                or any(m.sale_line_id or m.purchase_line_id or m.origin_returned_move_id
                       or m.company_id != company or m.location_id != source or m.location_dest_id != transit
                       for m in moves)
                or any(l.location_id != source or l.location_dest_id != transit or l.company_id != company
                       or not l.product_id.is_storable or not isfinite(l.quantity) for l in details)
                or details.move_id != moves):
            raise ValidationError(_('Select a completed company transfer from warehouse stock to its own transit location.'))
        downstream = moves.move_dest_ids.filtered(lambda m: m.state != 'cancel')
        downstream.check_access('read')
        receiving = downstream.picking_id
        receiving.check_access('read')
        if (len(receiving) != 1 or receiving.company_id != company or receiving.picking_type_code != 'internal'
                or receiving.state not in ('waiting', 'confirmed', 'assigned') or receiving.sale_id
                or receiving.location_id != transit or receiving.location_dest_id.usage != 'internal'
                or receiving.location_dest_id.company_id != company
                or any(len(m.move_dest_ids & downstream) != 1 or m.move_dest_ids.filtered(
                    lambda d: d in downstream and d.product_id != m.product_id) for m in moves)
                or any(m.sale_line_id or m.purchase_line_id or m.origin_returned_move_id
                       or m.move_orig_ids != (m.move_orig_ids & moves)
                       or m.company_id != company or m.picking_id != receiving or m.location_id != transit
                       or m.location_dest_id != receiving.location_dest_id for m in downstream)):
            raise ValidationError(_('The native transfer must lead to one open receiving transfer of the same company.'))
        warehouses = self.env['stock.warehouse'].search([('company_id', '=', company.id)])
        loading_wh = warehouses.filtered(lambda wh: source.parent_path.startswith(wh.lot_stock_id.parent_path))
        receiving_wh = warehouses.filtered(lambda wh: receiving.location_dest_id.parent_path.startswith(
            wh.lot_stock_id.parent_path))
        if len(loading_wh) != 1 or len(receiving_wh) != 1 or loading_wh == receiving_wh:
            raise ValidationError(_('Identify two distinct company warehouses using their real stock locations.'))
        partners = loading_wh.partner_id | receiving_wh.partner_id
        partners.check_access('read')
        if not all(p and (p.street or p.street2) and p.country_id for p in (loading_wh.partner_id, receiving_wh.partner_id)):
            raise ValidationError(_('Complete the physical street and country of both company warehouses.'))
        return receiving, loading_wh, receiving_wh, details

    def action_mg_open_internal_transport(self):
        self._mg_internal_scope()
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset()
        Order = self.env['mg.transport.order']
        prior = Order.search([('mg_internal_loading_id', '=', self.id)], limit=1)
        if prior:
            prior.mg_internal_receiving_id.check_access('read')
            order = prior
        else:
            Order.check_access('create')
            receiving, loading_wh, receiving_wh, details = self._mg_internal_candidates()
            kg = self.env.ref('uom.product_uom_kgm')
            env_context = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
            order = super(TransportOrder, Order.with_context(env_context)).create({
                'company_id': self.company_id.id, 'partner_id': receiving_wh.partner_id.id, 'route_id': False,
                'amount': 0, 'currency_id': self.company_id.currency_id.id,
                'mg_internal_loading_id': self.id, 'mg_internal_receiving_id': receiving.id,
                'mg_internal_origin_id': loading_wh.id, 'mg_internal_destination_id': receiving_wh.id,
                'mg_internal_origin_address': loading_wh.partner_id.contact_address,
                'mg_internal_destination_address': receiving_wh.partner_id.contact_address,
            })
            values = []
            for line in details.sorted('id'):
                unit = line.product_uom_id
                weighed = unit._has_common_reference(kg)
                values.append({
                    'order_id': order.id, 'name': line.product_id.display_name, 'product_id': line.product_id.id,
                    'quantity': line.quantity, 'uom_id': unit.id,
                    'unit_weight_kg': unit._compute_quantity(1, kg, round=False) if weighed else 0,
                    'mg_internal_move_line_id': line.id,
                    'mg_internal_mass_state': 'verified' if weighed else 'unknown',
                })
            Lines = self.env['mg.transport.order.line'].with_context(env_context)
            super(TransportLine, Lines).create(values)
        return {'type': 'ir.actions.act_window', 'name': _('Internal transport draft'),
                'res_model': 'mg.transport.order', 'res_id': order.id, 'view_mode': 'form'}
