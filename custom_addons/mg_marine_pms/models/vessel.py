from odoo import _, api, fields, models


class Vessel(models.Model):
    _inherit = 'mg.vessel'

    mg_pms_open_count = fields.Integer(string='طلبات صيانة مفتوحة', compute='_mg_compute_pms_counts')
    mg_pms_overdue_count = fields.Integer(string='متأخرة عن الموعد', compute='_mg_compute_pms_counts')
    mg_pms_critical_count = fields.Integer(string='طلبات معدات حرجة', compute='_mg_compute_pms_counts')

    def _mg_pms_domain(self, bucket):
        self.ensure_one()
        self.check_access('read')
        equipment = self.env['maintenance.equipment'].with_context(active_test=False)
        equipment.check_access('read')
        self.env['maintenance.request'].check_access('read')
        equipment_domain = [('mg_vessel_id', '=', self.id), ('company_id', '=', self.company_id.id)]
        if bucket == 'critical':
            equipment_domain.append(('mg_critical', '=', True))
        domain = [('company_id', '=', self.company_id.id), ('archive', '=', False),
                  ('stage_id.done', '=', False), ('equipment_id', 'in', equipment.search(equipment_domain).ids)]
        if bucket == 'overdue':
            domain.extend([('schedule_end', '!=', False), ('schedule_end', '<', fields.Datetime.now())])
        return domain

    @api.depends_context('uid', 'company')
    @api.depends('company_id', 'equipment_ids', 'equipment_ids.mg_critical',
                 'equipment_ids.maintenance_ids.archive', 'equipment_ids.maintenance_ids.stage_id.done',
                 'equipment_ids.maintenance_ids.schedule_end')
    def _mg_compute_pms_counts(self):
        requests = self.env['maintenance.request']
        allowed = requests.has_access('read') and self.env['maintenance.equipment'].has_access('read')
        for vessel in self:
            for key in ('open', 'overdue', 'critical'):
                vessel['mg_pms_' + key + '_count'] = (
                    requests.search_count(vessel._mg_pms_domain(key)) if vessel.id and allowed else 0
                )

    def _mg_action_pms(self, bucket, title):
        return {
            'type': 'ir.actions.act_window', 'name': title, 'res_model': 'maintenance.request',
            'view_mode': 'list,form', 'domain': self._mg_pms_domain(bucket),
            'context': {'create': False},
        }

    def action_mg_pms_open(self):
        return self._mg_action_pms('open', _('طلبات صيانة السفينة المفتوحة'))

    def action_mg_pms_overdue(self):
        return self._mg_action_pms('overdue', _('طلبات تجاوزت موعد الصيانة'))

    def action_mg_pms_critical(self):
        return self._mg_action_pms('critical', _('طلبات صيانة المعدات الحرجة'))
