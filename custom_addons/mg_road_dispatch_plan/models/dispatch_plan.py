from collections import OrderedDict
import os

from odoo import _, api, Command, fields, models
from odoo.exceptions import AccessError, UserError

from odoo.addons.mg_road_map_route.models.maps import RoutingError

from .group_route import build_group_route


class RoadDispatchPlan(models.Model):
    _name = 'mg.road.dispatch.plan'
    _description = 'خطة رحلة برية مجمعة من الإذن الأصلي'
    _rec_name = 'authorization_id'
    _check_company_auto = True

    authorization_id = fields.Many2one(
        'mg.road.trip.authorization', string='اعتماد أجرة الرحلة', required=True,
        check_company=True, ondelete='restrict', readonly=True, copy=False, index=True)
    company_id = fields.Many2one(related='authorization_id.company_id', store=True, index=True)
    currency_id = fields.Many2one(related='authorization_id.currency_id', readonly=True)
    freight_amount = fields.Monetary(related='authorization_id.amount', string='أجرة الرحلة المعتمدة')
    order_ids = fields.Many2many('mg.transport.order', string='أوامر النقل المرتبطة',
                                 readonly=True, copy=False, check_company=True)
    stop_ids = fields.One2many('mg.road.dispatch.stop', 'plan_id', string='المحطات الفعلية', readonly=True)
    weight_state = fields.Selection([
        ('stock_mass', 'جميع الأوزان من الكميات المخزنية الوزنية'),
        ('reference', 'يشمل تقديرات مرجعية'),
        ('unknown', 'الوزن غير مكتمل'),
    ], string='توثيق الوزن', required=True, readonly=True, copy=False)
    payload_kg = fields.Float(string='وزن البضاعة بالكيلوغرام', readonly=True, copy=False, digits=(16, 6))
    routing_state = fields.Selection([
        ('pending', 'بانتظار قياس المسار'), ('ready', 'المسار مقاس'),
        ('stale', 'الاعتماد أو العناوين تغيرت'), ('restricted', 'عنوان غير مخوّل للخرائط'),
        ('ambiguous', 'عنوان غير واضح'), ('no_road', 'تعذر إيجاد مسار قيادة'),
        ('invalid_stops', 'عدد المحطات خارج النطاق'), ('provider', 'تعذر القياس من المزود'),
    ], default='pending', required=True, string='حالة قياس المسار', readonly=True, copy=False, index=True)
    distance_km = fields.Float(string='مسافة كامل الرحلة (كم)', digits=(16, 3), readonly=True, copy=False)
    duration_minutes = fields.Float(string='مدة القيادة (دقائق)', readonly=True, copy=False)
    route_geometry = fields.Json(readonly=True, copy=False)
    routed_at = fields.Datetime(string='وقت قياس المسار', readonly=True, copy=False)
    approval_state = fields.Selection(related='authorization_id.state', string='حالة اعتماد الأجرة الحالية')

    _one_per_approval = models.Constraint(
        'UNIQUE(authorization_id)', 'لهذا الاعتماد خطة محفوظة؛ افتحها بدل إنشاء خطة ثانية.')

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('أنشئ الخطة من اعتماد أجرة رحلة قائم فقط.'))

    def write(self, vals):
        if vals:
            raise AccessError(_('المحطات وبيانات الخطة تأتي من مصادرها الأصلية.'))
        return super().write(vals)

    @api.model
    def _mg_create_from_authorization(self, authorization):
        authorization.ensure_one()
        if not self.env.user.has_group('mg_land_transport.group_transport_manager'):
            raise AccessError(_('يلزم مدير نقل لإنشاء الخطة.'))
        authorization.check_access('read')
        authorization.lock_for_update(allow_referencing=True)
        authorization.invalidate_recordset()
        plan = self.search([('authorization_id', '=', authorization.id)], limit=1)
        if plan:
            return plan
        authorization._require_approved()
        orders = authorization.source_order_ids
        orders.check_access('read')
        orders.mg_loading_picking_id.check_access('read')
        orders.mg_loading_sale_id.check_access('read')
        if not orders or any(order.route_id or not order.mg_predeparture_source for order in orders):
            raise UserError(_('خطة العناوين تتطلب أذون تجهيز أصلية، لا مسارات قديمة.'))
        origin, destinations = OrderedDict(), OrderedDict()
        order_index = orders.sorted(lambda rec: (rec.mg_loading_picking_id.date_done, rec.id))
        for order in order_index:
            origin_site = order.mg_loading_warehouse_id.partner_id
            customer_site = order.mg_ship_to_id
            (origin_site | customer_site).check_access('read')
            for target, kind, site, address in (
                (origin, 'load', origin_site, order.mg_loading_address),
                (destinations, 'unload', customer_site, order.mg_ship_to_address),
            ):
                if not site or not address:
                    raise UserError(_('كل محطة تحتاج جهة وعنوانًا مثبتين في الإذن المخزني.'))
                values = target.setdefault((site.id, address), {
                    'kind': kind, 'partner_id': site.id, 'address': address,
                    'address_lang': order.create_uid.lang or 'en_US', 'source_ids': [],
                })
                values['source_ids'].append(order.id)
        if len(origin) + len(destinations) > 50:
            raise UserError(_('قسّم خطة الرحلة إلى عدد محطات يقبله مزود المسار.'))
        states = orders.mapped('mg_loading_mass_state')
        status = ('unknown' if not states or any(
            state not in ('recorded', 'reference') for state in states
        ) else 'reference' if 'reference' in states else 'stock_mass')
        plan = self._mg_create_plan_record({
            'authorization_id': authorization.id, 'order_ids': [Command.set(orders.ids)],
            'weight_state': status, 'payload_kg': (sum(orders.mapped('mg_loading_net_weight_kg'))
                                                  if status != 'unknown' else 0),
        })
        stops = []
        for seq, stop in enumerate([*origin.values(), *destinations.values()], 1):
            values = dict(stop)
            values['order_ids'] = [Command.set(values.pop('source_ids'))]
            values.update(plan_id=plan.id, sequence=seq * 10)
            stops.append(values)
        self.env['mg.road.dispatch.stop']._mg_create_stops(stops)
        return plan

    @api.model
    def _mg_create_plan_record(self, values):
        env_context = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(RoadDispatchPlan, self.with_context(env_context)).create(values)

    def _mg_open_sources(self, field_name, title):
        self.ensure_one()
        self.check_access('read')
        self.order_ids.check_access('read')
        records = self.order_ids.mapped(field_name)
        records.check_access('read')
        return {'type': 'ir.actions.act_window', 'name': title, 'res_model': records._name,
                'view_mode': 'list,form', 'domain': [('id', 'in', records.ids)], 'target': 'current'}

    def action_open_sales(self):
        return self._mg_open_sources('mg_loading_sale_id', _('أوامر البيع الأصلية'))

    def action_open_pickings(self):
        return self._mg_open_sources('mg_loading_picking_id', _('أذون تجهيز المخزون'))

    def action_open_carrier_purchase(self):
        self.ensure_one()
        self.check_access('read')
        return self.authorization_id.action_open_purchase_trace()

    def action_open_readiness(self):
        self.ensure_one()
        self.check_access('read')
        self.authorization_id._require_approved()
        if self.routing_state != 'ready' or self.weight_state != 'stock_mass':
            raise UserError(_('أكمل قياس المسار ووثّق الوزن المخزني قبل فحص الجاهزية.'))
        doc = self.authorization_id.fare_id.action_open_readiness_check()
        doc['context'] = dict(doc.get('context', {}), default_payload_kg=self.payload_kg)
        return doc

    @api.model
    def _cron_mg_measure_dispatch_plans(self):
        key = os.environ.get('MG_ORS_API_KEY')
        if not key:
            return
        for plan in self.sudo().search(self._mg_cron_measurement_domain(), order='id', limit=1):
            plan.with_company(plan.company_id)._mg_measure_route(key)

    @api.model
    def _mg_cron_measurement_domain(self):
        return [('routing_state', '=', 'pending'), ('company_id.mg_road_map_enabled', '=', True)]

    def _mg_measure_route(self, key):
        self.ensure_one()
        if not self.try_lock_for_update(allow_referencing=True):
            return
        self.invalidate_recordset(['routing_state'])
        if self.routing_state != 'pending':
            return
        if not self._mg_lock_measurement_source():
            return
        try:
            if not self._mg_measurement_source_valid():
                raise RoutingError('stale')
            stops = self.stop_ids.sorted('sequence')
            sites = []
            for stop in stops:
                partner = stop.partner_id.with_context(lang=stop.address_lang)
                if partner.contact_address != stop.address:
                    raise RoutingError('stale')
                if not partner.sudo().mg_road_map_export_ok:
                    raise RoutingError('restricted')
                if not partner.country_id.code:
                    raise RoutingError('ambiguous')
                sites.append((partner._display_address(without_company=True).strip(), partner.country_id.code))
            result = build_group_route(sites, key)
            total, duration, shape = result
        except RoutingError as issue:
            super(RoadDispatchPlan, self).write({'routing_state': str(issue)})
        else:
            super(RoadDispatchPlan, self).write({
                'routing_state': 'ready', 'distance_km': total / 1000, 'duration_minutes': duration / 60,
                'route_geometry': shape, 'routed_at': fields.Datetime.now(),
            })
            self._mg_log_ordered_route_result(stops, result)

    @api.private
    def _mg_log_ordered_route_result(self, stops, result):
        """Optional bridge after writing the successful planning measurement."""
        return None



    def _mg_lock_measurement_source(self):
        if not self.authorization_id.try_lock_for_update(allow_referencing=True):
            return False
        self.authorization_id.invalidate_recordset()
        return True

    def _mg_measurement_source_valid(self):
        return self.authorization_id._approval_is_valid()


class RoadDispatchStop(models.Model):
    _name = 'mg.road.dispatch.stop'
    _description = 'محطة من عناوين إذن التحميل والتسليم'
    _order = 'sequence, id'
    _check_company_auto = True

    plan_id = fields.Many2one('mg.road.dispatch.plan', required=True, ondelete='cascade', readonly=True, index=True)
    company_id = fields.Many2one(related='plan_id.company_id', store=True, index=True)
    sequence = fields.Integer(string='الترتيب', readonly=True)
    kind = fields.Selection([('load', 'تحميل'), ('unload', 'تسليم')], string='نوع المحطة',
                            required=True, readonly=True)
    partner_id = fields.Many2one('res.partner', string='موقع المحطة', required=True,
                                 check_company=True, readonly=True, ondelete='restrict')
    address = fields.Text(string='العنوان الموثق', required=True, readonly=True)
    address_lang = fields.Char(required=True, readonly=True)
    order_ids = fields.Many2many('mg.transport.order', string='الأذون المرتبطة', readonly=True, check_company=True)

    _unique_position = models.Constraint('UNIQUE(plan_id, sequence)', 'رقم المحطة مكرر في الخطة.')

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('تأتي المحطات من عناوين الإذون المعتمدة فقط.'))

    @api.model
    def _mg_create_stops(self, values):
        clean = {k: v for k, v in self.env.context.items() if not k.startswith('default_')}
        return super(RoadDispatchStop, self.with_context(clean)).create(values)

    def write(self, vals):
        if vals:
            raise AccessError(_('بيانات المحطة ثابتة.'))
        return super().write(vals)


class RoadAuthorization(models.Model):
    _inherit = 'mg.road.trip.authorization'

    def action_open_dispatch_plan(self):
        self.ensure_one()
        self.check_access('read')
        plan = self.env['mg.road.dispatch.plan']._mg_create_from_authorization(self)
        return {'type': 'ir.actions.act_window', 'name': _('خطة الرحلة المجمعة'),
                'res_model': plan._name, 'res_id': plan.id, 'view_mode': 'form', 'target': 'current'}
