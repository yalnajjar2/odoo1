from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


class RoadFare(models.Model):
    _inherit = 'mg.road.trip.fare'

    authorization_revision = fields.Integer(default=0, readonly=True, copy=False)

    def _mg_source_manifest(self):
        self.ensure_one()
        self.check_access('read')
        orders = self.order_ids.sorted('id')
        orders.check_access('read')
        if (self.state != 'quoted' or not orders or not self.tariff_id or any(
                order.state != 'draft' or not order.mg_predeparture_source or order.mg_trip_fare_id != self
                or order.company_id != self.company_id or order.currency_id != self.currency_id
                or order.mg_origin_zone_id != self.origin_id or order.mg_destination_zone_id != self.destination_id
                for order in orders)):
            raise UserError(_('يلزم تقدير نشط بإذون تجهيز مطابقة لم تُعالج في مسار آخر.'))
        customers = orders.partner_id
        if len(customers) != 1 or any(not order.partner_id for order in orders):
            raise ValidationError(_('اعتماد الرحلة بهذه الدفعة يتطلب عميلًا واحدًا؛ لم تُعتمد سياسة تعدد العملاء بعد.'))
        documents = []
        for order in orders:
            picking = order.mg_loading_picking_id
            picking.check_access('read')
            order.mg_loading_sale_id.check_access('read')
            lines = order.line_ids.sorted('id')
            lines.check_access('read')
            if (not picking or picking.state != 'done' or picking.company_id != self.company_id
                    or not lines or order.invoice_id or order.mg_zone_tariff_id):
                raise UserError(_('لا تعتمد مسودة بلا مستند تجهيز مكتمل، أو سبق ربطها بتعرفة أو فاتورة.'))
            source_rows = []
            for line in lines:
                move = line.mg_loading_move_id
                move.check_access('read')
                if (not move or move.picking_id != picking or move.state != 'done'
                        or move.product_id != line.product_id or move.product_uom != line.uom_id
                        or line.uom_id.compare(move.quantity, line.quantity) != 0):
                    raise UserError(_('تختلف الكمية أو الصنف عن حركة التجهيز الأصلية.'))
                order._mg_validate_pack_chain(move, order.mg_loading_sale_id, order.mg_loading_warehouse_id)
                source_rows.append({'line': line.id, 'move': move.id, 'quantity': line.quantity,
                                    'product': line.product_id.id, 'uom': line.uom_id.id})
            documents.append({'order': order.id, 'picking': picking.id, 'sale': order.mg_loading_sale_id.id,
                              'warehouse': order.mg_loading_warehouse_id.id, 'ship_to': order.mg_ship_to_id.id,
                              'lines': source_rows})
        return {'fare': self.id, 'company': self.company_id.id, 'customer': customers.id,
                'amount': self.amount, 'currency': self.currency_id.id, 'tariff': self.tariff_id.id,
                'origin': self.origin_id.id, 'destination': self.destination_id.id,
                'rate_date': fields.Date.to_string(self.rate_date), 'documents': documents}

    def action_open_trip_authorization(self):
        self._check_manager()
        M = self.env['mg.road.trip.authorization']
        authorization = M.search([('fare_id', '=', self.id)], limit=1)
        if not authorization:
            self._lock_sources()
            manifest = self._mg_source_manifest()
            with self.env.cr.savepoint():
                self._mg_touch_authorization_revision()
                authorization = M._mg_create_from_fare(self, manifest)
        return {'type': 'ir.actions.act_window', 'name': _('اعتماد الرحلة المقترحة'),
                'res_model': M._name, 'view_mode': 'form', 'res_id': authorization.id, 'target': 'current'}

    def action_cancel(self):
        self._check_manager()
        if self.env['mg.road.trip.authorization'].search_count([
                ('fare_id', '=', self.id), ('state', '!=', 'cancelled')]):
            raise UserError(_('ألغِ طلب اعتماد الرحلة أولًا لحفظ أثر الموافقة قبل تحرير الأذون.'))
        return super().action_cancel()


class RoadTripAuthorization(models.Model):
    _name = 'mg.road.trip.authorization'
    _description = 'اعتماد تقدير رحلة نقل برية'
    _inherit = 'mg.approval.mixin'
    _check_company_auto = True

    fare_id = fields.Many2one('mg.road.trip.fare', string='تقدير الأجرة المرجعي', required=True,
                              readonly=True, check_company=True, ondelete='restrict', copy=False)
    source_manifest = fields.Json(readonly=True, copy=False)
    source_order_ids = fields.Many2many(related='fare_id.order_ids', string='أذون التجهيز المرتبطة بالطلب')
    _one_per_fare = models.Constraint('UNIQUE(fare_id)', 'يوجد طلب محفوظ لهذا التقدير؛ افتح الطلب نفسه.')

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('أنشئ الاعتماد من تقدير الرحلة الأصلي فقط.'))

    @api.model
    def _mg_create_from_fare(self, fare, manifest):
        return super(RoadTripAuthorization, self.with_context({
            k: v for k, v in self.env.context.items() if not k.startswith('default_')
        })).create({
            'fare_id': fare.id, 'name': fare.name, 'company_id': fare.company_id.id,
            'currency_id': fare.currency_id.id, 'amount': fare.amount,
            'partner_id': manifest['customer'], 'source_manifest': manifest,
        })

    def write(self, vals):
        if vals:
            raise AccessError(_('مبلغ الرحلة ومراجع الأذون ثابتة؛ استخدم إجراءات الاعتماد.'))
        return super().write(vals)

    def _approval_material_payload(self):
        payload = super()._approval_material_payload()
        current = self.fare_id._mg_source_manifest()
        if current != self.source_manifest:
            raise UserError(_('تغيّر دليل الأذون؛ ألغِ الطلب والتقدير ثم أنشئ مستندًا صحيحًا.'))
        payload['road_fare_manifest'] = current
        return payload

    def _submit_approval(self, emergency=False, revalidation=False):
        if emergency or revalidation:
            raise UserError(_('يدعم هذا الطلب الاعتماد العادي فقط.'))
        for rec in self:
            rec._approval_material_payload()
        return super()._submit_approval()

    def action_reset_approval(self):
        if self.filtered(lambda r: r.state == 'cancelled'):
            raise UserError(_('لا يُعاد فتح طلب اعتماد ملغى.'))
        return super().action_reset_approval()

    @api.ondelete(at_uninstall=False)
    def _mg_keep_authorization(self):
        raise UserError(_('ألغِ الطلب بدل حذفه لحفظ أثر العملية.'))
