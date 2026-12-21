{
    'name': 'MG Direct Port Transfer Preflight',
    'version': '19.0.1.0.0',
    'license': 'LGPL-3',
    'author': 'MG Logistics',
    'depends': ['mg_port_discharge', 'mg_port_stock_gate', 'mg_external_sea', 'mg_land_transport'],
    'data': ['security/preflight.xml', 'security/ir.model.access.csv', 'views/preflight.xml'],
    'installable': True,
}
