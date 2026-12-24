from odoo import _, api, models
from odoo.exceptions import AccessError

PROTECTED = {'mg.marine.environment.plan', 'mg.marine.environment.observation.link'}


class Attachment(models.Model):
    _inherit = 'ir.attachment'

    @api.model
    def _mg_maritime_models(self):
        return super()._mg_maritime_models() | PROTECTED

    @api.model_create_multi
    def create(self, vals_list):
        default_model = (self.default_get(['res_model']).get('res_model')
                         if any('res_model' not in values for values in vals_list) else None)
        if any(values.get('res_model', default_model) in PROTECTED for values in vals_list):
            raise AccessError(_('Measurement observation references do not accept attachments.'))
        return super().create(vals_list)

    def write(self, vals):
        if vals.get('res_model') in PROTECTED:
            raise AccessError(_('Measurement observation references do not accept attachments.'))
        return super().write(vals)
