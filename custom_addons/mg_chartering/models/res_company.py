from odoo import fields, models


class ResCompany(models.Model):
    _inherit = 'res.company'

    mg_block_charter_native_credit_warning = fields.Boolean(
        string='Enforce Customer Credit Limit for Maritime Confirmations',
        groups='base.group_system',
        help='Block maritime quotation confirmation when Odoo raises its native customer credit warning.',
    )
