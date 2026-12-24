from odoo import _, api, models
from odoo.exceptions import AccessError


class Attachment(models.Model):
    _inherit = 'ir.attachment'

    @api.model
    def _mg_maritime_models(self):
        return super()._mg_maritime_models() | {'mg.crew.qualification'}

    @api.model_create_multi
    def create(self, vals_list):
        default_model = (self.default_get(['res_model']).get('res_model')
                         if any('res_model' not in values for values in vals_list) else None)
        if any(values.get('res_model', default_model) == 'mg.crew.qualification'
               for values in vals_list):
            raise AccessError(_('Store only a professional reference here, not an attached document.'))
        return super().create(vals_list)

    def write(self, values):
        if values.get('res_model') == 'mg.crew.qualification':
            raise AccessError(_('Store only a professional reference here, not an attached document.'))
        return super().write(values)
