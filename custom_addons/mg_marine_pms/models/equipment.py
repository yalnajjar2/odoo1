from odoo import api, fields, models, _
from odoo.addons.mg_maritime_security.models.bindings import check_targets
from odoo.exceptions import ValidationError


class MarineEquipment(models.Model):
    _inherit = 'maintenance.equipment'

    mg_parent_equipment_id = fields.Many2one(
        'maintenance.equipment', string='المعدة الرئيسية', index=True,
        check_company=True, copy=False, ondelete='restrict')
    mg_component_ids = fields.One2many(
        'maintenance.equipment', 'mg_parent_equipment_id', string='المكوّنات')

    @api.model_create_multi
    def create(self, vals_list):
        check_targets(self, vals_list, {'mg_parent_equipment_id': 'maintenance.equipment'}, creating=True)
        return super().create(vals_list)

    def write(self, vals):
        check_targets(self, [vals], {'mg_parent_equipment_id': 'maintenance.equipment'})
        return super().write(vals)

    @api.constrains('mg_parent_equipment_id', 'mg_vessel_id', 'company_id')
    def _check_marine_tree(self):
        parents = self.mapped('mg_parent_equipment_id')
        if parents:
            if self._has_cycle('mg_parent_equipment_id'):
                raise ValidationError(_('لا يمكن ربط المعدة بنفسها أو بأحد مكوّناتها التابعة.'))
            pending = parents
            while pending:
                pending = pending.mapped('mg_parent_equipment_id') - parents
                parents |= pending
            parents.check_access('read')
            # Serialize edge edits with parent reassignment under repeatable read.
            parents.check_access('write')
            parents.lock_for_update()
            for parent in parents:
                super(MarineEquipment, parent).write({'write_date': fields.Datetime.now()})
        for item in self:
            parent = item.mg_parent_equipment_id
            if parent and (not item.mg_vessel_id or item.mg_vessel_id != parent.mg_vessel_id
                           or not item.company_id or item.company_id != parent.company_id
                           or item.company_id != item.mg_vessel_id.company_id):
                raise ValidationError(_('يجب أن تتبع المعدة ومكوّناتها السفينة والشركة نفسيهما.'))
            # Existence only, including archived children hidden after a vessel change.
            if item.sudo().with_context(active_test=False).search_count([
                ('mg_parent_equipment_id', '=', item.id), '|',
                ('mg_vessel_id', '!=', item.mg_vessel_id.id),
                ('company_id', '!=', item.company_id.id)], limit=1):
                raise ValidationError(_('افصل المكوّنات التابعة قبل تغيير السفينة أو الشركة.'))
