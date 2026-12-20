from odoo import _, api, fields, models
from odoo.exceptions import AccessError, ValidationError


class MarineEquipment(models.Model):
    _inherit = 'maintenance.equipment'

    mg_pms_parent_id = fields.Many2one(
        'maintenance.equipment', string='المعدة الأم', check_company=True,
        index=True, ondelete='restrict', copy=False,
    )
    mg_pms_child_ids = fields.One2many(
        'maintenance.equipment', 'mg_pms_parent_id', string='المكونات التابعة', copy=False,
    )
    mg_pms_tree_revision = fields.Integer(readonly=True, copy=False, default=0)

    def _mg_pms_ancestors(self, forbidden=None):
        nodes = self.browse()
        current = self
        while current:
            current.check_access('read')
            if current & nodes or (forbidden and current & forbidden):
                raise ValidationError(_('لا يمكن ربط المعدة بنفسها أو بأحد مكوناتها.'))
            nodes |= current
            current = current.mg_pms_parent_id
        return nodes

    def _mg_pms_guard(self):
        self.check_access('write')
        self.lock_for_update(allow_referencing=True)
        self.invalidate_recordset(['mg_vessel_id', 'company_id', 'mg_pms_parent_id', 'mg_pms_tree_revision'])
        # Persist writes across the traversed path so concurrent RR transactions
        # cannot accept a stale graph, even when they touch different children.
        for node in self.sorted('id'):
            super(MarineEquipment, node).write({'mg_pms_tree_revision': node.mg_pms_tree_revision + 1})

    @api.constrains('mg_pms_parent_id', 'mg_vessel_id', 'company_id')
    def _mg_pms_check_parent(self):
        for equipment in self:
            parent = equipment.mg_pms_parent_id
            if parent:
                parent.check_access('read')
                if (not equipment.mg_vessel_id or not equipment.company_id
                        or parent.mg_vessel_id != equipment.mg_vessel_id or parent.company_id != equipment.company_id):
                    raise ValidationError(_('يجب أن تنتمي المعدة الأم والمكوّن إلى السفينة والشركة نفسيهما.'))
                parent._mg_pms_ancestors(equipment)

    @api.model_create_multi
    def create(self, vals_list):
        if any({'mg_pms_tree_revision', 'mg_pms_child_ids'} & vals.keys() for vals in vals_list):
            raise AccessError(_('أنشئ علاقة المكوّن من حقل المعدة الأم فقط.'))
        defaults = self.default_get(['mg_pms_parent_id'])
        values = [dict(vals, mg_pms_parent_id=vals.get('mg_pms_parent_id', defaults.get('mg_pms_parent_id')),
                       mg_pms_tree_revision=0, mg_pms_child_ids=[]) for vals in vals_list]
        parents = self.browse()
        for vals in values:
            if vals['mg_pms_parent_id']:
                parents |= self.browse(vals['mg_pms_parent_id'])._mg_pms_ancestors()
        with self.env.cr.savepoint():
            if parents:
                parents._mg_pms_guard()
            return super().create(values)

    def write(self, vals):
        if {'mg_pms_tree_revision', 'mg_pms_child_ids'} & vals.keys():
            raise AccessError(_('عدّل علاقة المكوّن من حقل المعدة الأم فقط.'))
        if not {'mg_pms_parent_id', 'company_id', 'mg_vessel_id'} & vals.keys():
            return super().write(vals)
        if not self:
            return True
        self.check_access('write')
        if 'mg_pms_parent_id' in vals and len(self) != 1:
            raise ValidationError(_('عدّل المعدة الأم لمكوّن واحد في كل مرة.'))
        locked = self
        if 'mg_pms_parent_id' in vals:
            if self.mg_pms_parent_id:
                locked |= self.mg_pms_parent_id._mg_pms_ancestors()
            if vals['mg_pms_parent_id']:
                locked |= self.browse(vals['mg_pms_parent_id'])._mg_pms_ancestors(self)
        with self.env.cr.savepoint():
            locked._mg_pms_guard()
            moving = self.filtered(lambda rec: (
                ('company_id' in vals and (vals['company_id'] or False) != (rec.company_id.id or False))
                or ('mg_vessel_id' in vals and (vals['mg_vessel_id'] or False) != (rec.mg_vessel_id.id or False))))
            if moving and (moving.mg_pms_parent_id or self.with_context(active_test=False).sudo().search_count(
                    [('mg_pms_parent_id', 'in', moving.ids)], limit=1)):
                # Sudo only checks for hidden dependent rows; no IDs are returned to the caller.
                raise ValidationError(_('افصل علاقات المعدات التابعة قبل تغيير السفينة أو الشركة.'))
            return super().write(vals)
