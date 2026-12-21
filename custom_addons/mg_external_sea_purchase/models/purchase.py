from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError, ValidationError


_WORKFLOW = object()


class ShipmentLeg(models.Model):
    _inherit = 'mg.shipment.leg'

    mg_sea_payer = fields.Selection([
        ('company', 'Company'), ('supplier', 'Goods supplier'), ('customer', 'Customer'),
    ], string='Sea freight payer', copy=False, groups='mg_logistics_core.group_logistics_user')
    mg_sea_responsibility_ref = fields.Char(string='Freight responsibility reference', copy=False,
                                            groups='mg_logistics_core.group_logistics_user')

    def _check_freight_policy_manager(self):
        if not self.env.user.has_group('mg_logistics_core.group_logistics_manager'):
            raise AccessError(_('A logistics manager must set the sea freight payer.'))

    @api.model_create_multi
    def create(self, vals_list):
        scope = {'mg_sea_payer', 'mg_sea_responsibility_ref'}
        if any(scope.intersection(vals) for vals in vals_list) or any(
            'default_' + key in self.env.context for key in scope
        ):
            self._check_freight_policy_manager()
        records = super().create(vals_list)
        records._check_freight_responsibility()
        return records

    def write(self, vals):
        scope = {'mg_sea_payer', 'mg_sea_responsibility_ref', 'origin_id', 'destination_id', 'mode'}
        if scope.intersection(vals):
            if {'mg_sea_payer', 'mg_sea_responsibility_ref'}.intersection(vals):
                self._check_freight_policy_manager()
            self.check_access('write')
            self.mapped('shipment_id')._lock_operations()
            # Narrow elevation: existence-only guard; do not expose purchase data to logistics users.
            if self.env['purchase.order'].sudo().search_count([('mg_sea_leg_id', 'in', self.ids)], limit=1):
                raise UserError(_('Sea freight scope cannot change after an RFQ is linked.'))
        result = super().write(vals)
        if scope.intersection(vals):
            self._check_freight_responsibility()
        return result

    def _check_freight_responsibility(self):
        for leg in self:
            if not leg.mg_sea_payer and not leg.mg_sea_responsibility_ref:
                continue
            if leg.mode != 'sea' or not leg.mg_sea_payer or not (leg.mg_sea_responsibility_ref or '').strip():
                raise ValidationError(_('A sea leg requires both a payer and a freight responsibility reference.'))


class PurchaseOrder(models.Model):
    _inherit = 'purchase.order'

    mg_sea_leg_id = fields.Many2one('mg.shipment.leg', check_company=True, ondelete='restrict',
                                   string='External sea leg', index=True, copy=False,
                                   groups='mg_logistics_core.group_logistics_user')
    mg_sea_provider_role = fields.Selection([
        ('booking', 'Booking provider'), ('ocean_line', 'Operating shipping line'), ('forwarder', 'Freight forwarder'),
    ], string='Sea provider role', copy=False, groups='mg_logistics_core.group_logistics_user')
    mg_sea_service_date = fields.Date(string='Sea service date', copy=False,
                                      groups='mg_logistics_core.group_logistics_user')
    mg_sea_awarded_leg_id = fields.Many2one('mg.shipment.leg', check_company=True, ondelete='restrict',
                                           copy=False, readonly=True,
                                           groups='mg_logistics_core.group_logistics_user')
    mg_sea_award_qualification_id = fields.Many2one('mg.sea.provider.qualification', ondelete='restrict',
                                                    check_company=True, copy=False, readonly=True,
                                                    string='Award qualification',
                                                    groups='mg_logistics_core.group_logistics_user')

    _sea_vendor_once = models.Constraint('UNIQUE(mg_sea_leg_id, partner_id)', 'This provider already has an RFQ for this sea leg.')
    _sea_award_once = models.Constraint('UNIQUE(mg_sea_awarded_leg_id)', 'This sea leg already has an award.')
    _sea_fields = {'mg_sea_leg_id', 'mg_sea_provider_role', 'mg_sea_service_date'}
    _sea_system = {'mg_sea_awarded_leg_id', 'mg_sea_award_qualification_id'}
    _sea_audit = {'create_uid', 'write_uid', 'create_date', 'write_date'}

    def _sea_linked(self):
        # Existence only. A purchase-only user cannot modify managed orders through hidden fields.
        ids = self.sudo().filtered('mg_sea_leg_id').ids
        return self.browse(ids)

    def _sea_require_services(self):
        for order in self:
            order.check_access('read')
            lines = order.order_line.filtered(lambda line: not line.display_type)
            if not lines or any(line.product_id.type != 'service' for line in lines):
                raise ValidationError(_('A maritime RFQ must contain services only, separately from goods.'))

    def _sea_check_eligibility(self, award=False):
        self.ensure_one()
        self.check_access('write')
        if not self.env.user.has_group('mg_logistics_core.group_logistics_user'):
            raise AccessError(_('Logistics access is required for this maritime purchase.'))
        leg = self.mg_sea_leg_id
        leg.check_access('read')
        parent = leg.shipment_id
        parent._lock_operations()
        if parent.state in ('cancelled', 'delivered') or not parent.active:
            raise ValidationError(_('A maritime RFQ requires an active, open shipment.'))
        if leg.mode != 'sea' or leg.company_id != self.company_id or leg.mg_sea_payer != 'company':
            raise ValidationError(_('Only a company-paid sea leg of the same company can have a maritime RFQ.'))
        if not self.mg_sea_provider_role or not self.mg_sea_service_date:
            raise ValidationError(_('Enter the provider role and the service date.'))
        if self.mg_sea_service_date < fields.Date.context_today(self):
            raise ValidationError(_('A maritime RFQ cannot be awarded or linked for a past service date.'))
        self._sea_require_services()
        qualification = self.env['mg.sea.provider.qualification']._require_eligible(
            company=self.company_id, partner=self.partner_id, role=self.mg_sea_provider_role,
            origin=leg.origin_id, destination=leg.destination_id, service_date=self.mg_sea_service_date,
        )
        if award:
            qualification.lock_for_update()
        parent._touch_operation_revision()
        return qualification

    @api.model_create_multi
    def create(self, vals_list):
        supplied = self._sea_fields | self._sea_system | self._sea_audit | {'state'}
        defaults = {key: self.env.context['default_' + key] for key in supplied
                    if 'default_' + key in self.env.context}
        candidates = set()
        for vals in vals_list:
            effective = {**defaults, **vals}
            if self._sea_system.intersection(effective):
                raise AccessError(_('Award evidence is system-controlled.'))
            if any(effective.get(key) for key in self._sea_fields) and (
                not effective.get('mg_sea_leg_id') or effective.get('state', 'draft') != 'draft'
                or self._sea_audit.intersection(effective)
            ):
                raise ValidationError(_('Create maritime RFQs in draft with a sea leg.'))
            leg_id, vendor_id = effective.get('mg_sea_leg_id'), effective.get('partner_id')
            if leg_id and vendor_id:
                pair = (leg_id, vendor_id)
                if pair in candidates or self.search_count([('mg_sea_leg_id', '=', leg_id),
                                                           ('partner_id', '=', vendor_id)], limit=1):
                    raise ValidationError(_('This provider already has an RFQ for this sea leg.'))
                candidates.add(pair)
        records = super().create(vals_list)
        for order in records._sea_linked():
            order._sea_check_eligibility()
        return records

    def write(self, vals):
        internal = self.env.context.get('_mg_sea_workflow') is _WORKFLOW
        if self._sea_system.intersection(vals) and not internal:
            raise AccessError(_('Award evidence is system-controlled.'))
        linked = self._sea_linked()
        controlled = self._sea_fields | {'partner_id', 'company_id', 'currency_id'}
        if (linked or vals.get('mg_sea_leg_id')) and self._sea_audit.intersection(vals):
            raise AccessError(_('Award evidence is system-controlled.'))
        if linked and controlled.intersection(vals):
            raise AccessError(_('A linked maritime RFQ cannot change its scope, provider or currency.'))
        if linked and 'state' in vals:
            if vals['state'] in ('purchase', 'to approve') and not internal:
                raise AccessError(_('Use the native confirmation or approval action.'))
            if vals['state'] == 'draft' and linked.sudo().filtered('mg_sea_awarded_leg_id'):
                raise AccessError(_('An awarded maritime purchase cannot be reset to draft.'))
        if self._sea_fields.intersection(vals) and (
            not vals.get('mg_sea_leg_id') or vals.get('state', 'draft') != 'draft'
            or any(order.state != 'draft' for order in self)
        ):
            raise ValidationError(_('Link maritime scope only once to a draft RFQ.'))
        result = super().write(vals)
        if self._sea_fields.intersection(vals):
            for order in self._sea_linked():
                order._sea_check_eligibility()
        if 'order_line' in vals:
            self._sea_linked()._sea_require_services()
        return result

    def unlink(self):
        if self._sea_linked():
            raise AccessError(_('Cancel the linked RFQ to preserve its reference.'))
        return super().unlink()

    def button_confirm(self):
        for order in self._sea_linked().filtered(lambda order: order.state in ('draft', 'sent')):
            order._sea_check_eligibility()
        return super(PurchaseOrder, self.with_context(_mg_sea_workflow=_WORKFLOW)).button_confirm()

    def button_approve(self, force=False):
        linked = self._sea_linked()
        for order in linked:
            allowed = ('draft', 'sent', 'to approve') if self.env.context.get('_mg_sea_workflow') is _WORKFLOW else ('to approve',)
            if order.state not in allowed or not order._approval_allowed():
                raise UserError(_('This maritime RFQ is not ready for native purchase approval.'))
            if not self.env.user.has_group('purchase.group_purchase_manager') or order.create_uid == self.env.user:
                raise AccessError(_('An independent purchase manager must award the maritime RFQ.'))
            qualification = order._sea_check_eligibility(award=True)
            if self.search_count([('id', '!=', order.id), ('mg_sea_awarded_leg_id', '=', order.mg_sea_leg_id.id)], limit=1):
                raise ValidationError(_('This sea leg already has an award.'))
            order.with_context(_mg_sea_workflow=_WORKFLOW).write({
                'mg_sea_awarded_leg_id': order.mg_sea_leg_id.id,
                'mg_sea_award_qualification_id': qualification.id,
            })
        return super(PurchaseOrder, self.with_context(_mg_sea_workflow=_WORKFLOW)).button_approve(force=force)


class PurchaseLine(models.Model):
    _inherit = 'purchase.order.line'

    def _sea_assert_editable(self):
        orders = self.order_id._sea_linked()
        if orders and not self.env.user.has_group('mg_logistics_core.group_logistics_user'):
            raise AccessError(_('Logistics access is required for this maritime purchase.'))
        if orders.sudo().filtered('mg_sea_awarded_leg_id'):
            raise AccessError(_('Awarded maritime service lines cannot be added or materially changed.'))

    @api.model_create_multi
    def create(self, vals_list):
        records = super().create(vals_list)
        records._sea_assert_editable()
        for line in records.filtered(lambda line: not line.display_type and line.order_id._sea_linked()):
            if line.product_id.type != 'service':
                raise ValidationError(_('A maritime RFQ must contain services only, separately from goods.'))
        return records

    def write(self, vals):
        relevant = {'order_id', 'product_id', 'price_unit', 'product_qty', 'product_uom_id', 'tax_ids',
                    'discount', 'date_planned', 'display_type'}
        if 'order_id' in vals and (self.order_id | self.env['purchase.order'].browse(vals['order_id']))._sea_linked():
            raise AccessError(_('A maritime RFQ line cannot be moved to a different order.'))
        if relevant.intersection(vals):
            self._sea_assert_editable()
        result = super().write(vals)
        if {'product_id', 'display_type'}.intersection(vals):
            self.order_id._sea_linked()._sea_require_services()
        return result

    def unlink(self):
        self._sea_assert_editable()
        orders = self.order_id._sea_linked()
        result = super().unlink()
        orders._sea_require_services()
        return result
